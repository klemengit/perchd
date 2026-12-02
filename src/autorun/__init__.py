"""autorun: run autonomous Claude Code sessions under a shared daily usage cap."""


def main():
    """Entry point for the `autorun` command."""
    from autorun.cli import main as _main

    _main()
