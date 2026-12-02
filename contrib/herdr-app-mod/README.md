# perchd hub for the herdr app

A mod that shows the perchd hub over the herdr app on Alt+P. One hub keeps
running, so it shows at once after the first start.

Install:

```sh
cp -r contrib/herdr-app-mod/perchd ~/.config/herdr-app/mods/
```

Add to the `global` section of `~/.config/herdr-app/keys.json` (the app reloads it):

```json
"alt-p": "mod.open:perchd"
```

Alt+P shows the hub terminal (label `perchd.hub=1`, no space, no tab) as a peek
over the tab. If none runs, it starts `perchd --popup --resident --client herdr-app`
first. Esc goes to perchd. q, Enter after a jump, or Alt+P again hide the hub;
it keeps running. After a perchd update the hub ends on its next q or Enter,
and the next Alt+P starts the new version. `perchd stop` ends the hub.

The mod expects `perchd` at `~/.local/bin/perchd`. Its own overlay is an
invisible 2 px window that is open while the hub shows.
