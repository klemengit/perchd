# perchd popup for the herdr app

A mod that opens the perchd hub as a popup (90% x 90%) over the herdr app, the
way `perchd --popup` works in an hc-tui popup key.

Install:

```sh
cp -r contrib/herdr-app-mod/perchd ~/.config/herdr-app/mods/
```

Add to the `global` section of `~/.config/herdr-app/keys.json` (the app reloads it):

```json
"alt-p": "mod.open:perchd"
```

Alt+P starts `perchd --popup --client herdr-app` in a new core terminal (no space,
no tab, label `perchd.popup=1`). Esc goes to perchd. q, or Enter after a jump,
ends perchd and closes the popup. Alt+P again kills perchd and closes it.
The mod expects `perchd` at `~/.local/bin/perchd`.
