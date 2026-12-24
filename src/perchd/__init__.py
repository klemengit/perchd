"""perchd: run autonomous Claude Code sessions under a shared daily usage cap."""


def main():
    """Entry point for the `perchd` command."""
    import sys

    if sys.argv[1:] in (["show"], ["start"]):  # Hyprland keys: poke the window hub before any heavy import
        from perchd import window

        sys.exit(window.client(sys.argv[1]))
    if sys.argv[1:2] == ["hop"]:  # Hyprland keys again: the switcher's client stays light
        from perchd import hop

        sys.exit(hop.main(sys.argv[2:]))
    from perchd.cli import main as _main

    _main()
