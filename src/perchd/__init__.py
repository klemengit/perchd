"""perchd: run autonomous Claude Code sessions under a shared daily usage cap."""


def main():
    """Entry point for the `perchd` command."""
    from perchd.cli import main as _main

    _main()
