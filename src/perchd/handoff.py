"""Handoff: send a whole project folder to another machine (the pieces `perchd project-info`, `pack-project`
and `unpack-project` run; the hub pipes them over ssh).

What stays behind is fixed (`SKIP`: virtual environments, caches, secrets) plus the patterns in the
project's own `.handoff-exclude` (one per line, fnmatch on a file or folder name or on its path
relative to the project; `#` starts a comment).
"""

import fnmatch
import os
import subprocess
import tarfile
from pathlib import Path

SKIP = [".venv", "node_modules", "__pycache__", ".pytest_cache", ".pytest_tmp", ".ruff_cache", ".mypy_cache",
        ".env*", "*.pem", "*.key"]
MAX_BYTES = 2 * 1024 ** 3  # the hub refuses to send more than this


def patterns(root):
    """SKIP plus the lines of the project's `.handoff-exclude`."""
    extra = []
    f = Path(root) / ".handoff-exclude"
    if f.is_file():
        extra = [ln.strip().rstrip("/") for ln in f.read_text(errors="replace").splitlines()
                 if ln.strip() and not ln.lstrip().startswith("#")]
    return SKIP + extra


def skipped(rel, pats):
    """True when the relative path, or one of its parts, matches a pattern."""
    parts = rel.split("/")
    return any(fnmatch.fnmatchcase(rel, p) or any(fnmatch.fnmatchcase(x, p) for x in parts) for p in pats)


def walk(root):
    """Yield (relative path, absolute path, is_dir) for everything that travels; skipped folders are not entered."""
    pats = patterns(root)
    for cur, dirs, files in os.walk(root):
        rel = os.path.relpath(cur, root)
        base = "" if rel == "." else rel + "/"
        dirs[:] = sorted(d for d in dirs if not skipped(base + d, pats))
        for d in dirs:
            yield base + d, os.path.join(cur, d), True
        for f in sorted(files):
            if not skipped(base + f, pats):
                yield base + f, os.path.join(cur, f), False


def git(root, *args):
    """stdout of `git -C root ARGS`, or None when it fails."""
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def digest(path):
    """'size:sha1' of a file (files over 50 MB: 'size:big', never equal to a hash), None when it is missing."""
    import hashlib
    try:
        size = os.lstat(path).st_size
        if size > 50 * 1024 ** 2:
            return f"{size}:big"
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return f"{size}:{h.hexdigest()}"
    except OSError:
        return None


def info(path, base=None, hash_files=None):
    """What the hub needs to plan a handoff, for the folder `path` on this machine.

    {path (expanded), home, custom (has .handoff-exclude), exists, empty, size (bytes that would travel), files, newest (mtime), git, head,
    dirty (changed or untracked files that would travel, up to 200), hashes ({file: digest} of the dirty files,
    or of `hash_files`), pyproject}. With `base` (a commit of the other side) in a git folder
    also: base_known, base_is_ancestor (base is in this HEAD's history), behind (commits HEAD has beyond
    base), extra (up to 3 "hash subject" of HEAD's commits that base lacks).
    """
    p = Path(path).expanduser()
    out = {"path": str(p), "home": str(Path.home()), "exists": p.is_dir(), "empty": True, "size": 0, "files": 0,
           "newest": 0.0, "custom": (p / ".handoff-exclude").is_file(), "git": False, "head": None, "dirty": [], "hashes": {}, "pyproject": False}
    if not out["exists"]:
        return out
    out["empty"] = not any(p.iterdir())
    for _, ab, is_dir in walk(p):
        if is_dir:
            continue
        try:
            st = os.lstat(ab)
        except OSError:
            continue
        out["size"] += st.st_size
        out["files"] += 1
        out["newest"] = max(out["newest"], st.st_mtime)
    out["pyproject"] = (p / "pyproject.toml").is_file()
    out["git"] = (p / ".git").exists()
    if out["git"]:
        head = git(p, "rev-parse", "--verify", "-q", "HEAD")
        out["head"] = head.strip() if head else None
        st = git(p, "status", "--porcelain", "-uall") or ""
        pats = patterns(p)
        out["dirty"] = [f for f in (ln[3:].split(" -> ")[-1].strip('"') for ln in st.splitlines())
                        if not skipped(f, pats)][:200]
    if out["git"] or hash_files:
        out["hashes"] = {f: digest(p / f) for f in (hash_files if hash_files is not None else out["dirty"])}
    if out["git"]:
        if base:
            known = git(p, "cat-file", "-t", base) is not None
            out["base_known"] = known
            out["base_is_ancestor"] = bool(known and out["head"]
                                           and subprocess.run(["git", "-C", str(p), "merge-base", "--is-ancestor",
                                                               base, out["head"]]).returncode == 0)
            if known and out["head"]:
                n = git(p, "rev-list", "--count", f"{base}..HEAD")
                out["behind"] = int(n) if n and n.strip().isdigit() else 0
                out["extra"] = (git(p, "log", "-3", "--format=%h %s", f"{base}..HEAD") or "").splitlines()
            else:
                out["behind"], out["extra"] = 0, []
    return out


def pack(path, fileobj):
    """Write the folder as a tar.gz stream to `fileobj` (without the skipped files)."""
    root = Path(path).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"folder {path} does not exist on this machine")
    with tarfile.open(fileobj=fileobj, mode="w|gz") as tar:
        for rel, ab, is_dir in walk(root):
            ti = tar.gettarinfo(ab, arcname=rel)
            if ti is None or not (ti.isreg() or ti.isdir() or ti.issym()):
                continue  # sockets, pipes, devices
            if ti.isreg():
                with open(ab, "rb") as f:
                    tar.addfile(ti, f)
            else:
                tar.addfile(ti)


def unpack(path, fileobj):
    """Extract a tar.gz stream into `path` (made if missing), overwriting files, deleting nothing.

    Refuses a member with an absolute or `..` name, or one that would land outside `path`
    (through a symlink). Returns the number of members written.
    """
    dest = Path(path).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    real = os.path.realpath(dest)
    n = 0
    with tarfile.open(fileobj=fileobj, mode="r|gz") as tar:
        for m in tar:
            parts = m.name.split("/")
            if m.name.startswith("/") or ".." in parts:
                raise ValueError(f"refused unsafe path in the archive: {m.name}")
            if not (m.isreg() or m.isdir() or m.issym()):
                continue
            parent = os.path.realpath(os.path.join(real, os.path.dirname(m.name)))
            if parent != real and not parent.startswith(real + os.sep):
                raise ValueError(f"refused {m.name}: it would land outside the folder")
            tar.extract(m, real, filter="tar")
            n += 1
    return n
