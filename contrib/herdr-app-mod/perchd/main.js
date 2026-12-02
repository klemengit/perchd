// perchd hub as a popup. keys.json: "alt-p": "mod.open:perchd".
//
// Opening this mod starts `perchd --popup --client herdr-app` in a new herdr-core
// terminal that belongs to no space or tab (--no-parent, no herdr.* labels), shows it
// in a centred window (90% x 90%) and gives it the keyboard. Esc goes to perchd.
// The mod's own overlay is a 2 px window under the popup; pressing Alt+P again
// closes it, which ends perchd and closes the popup. When perchd exits (q, or Enter
// after a jump) the terminal goes away (--rm), the window closes with it and so does
// this overlay.

import { View, div } from "gpui-kit";
import { hc, exec, home, openOverlay, closeOverlay, props, terminals, focused, run, notify, checking } from "herdr";

export default class Perchd extends View {
  init(_props, cx) {
    if (checking()) return;
    this.address = null;
    this.win = null;
    this.gone = false;
    cx.spawn(async (cx) => {
      try {
        const r = await hc(["run", "--bg", "--json", "--no-parent", "--rm",
          "--label", "perchd.popup=1", "--cwd", home(),
          "--", `${home()}/.local/bin/perchd`, "--popup", "--client", "herdr-app"]);
        try { this.address = JSON.parse(r.stdout).address; } catch { this.address = null; }
        if (!this.address) throw new Error(`hc run failed: ${(r.stderr || r.stdout).trim()}`);
        if (this.gone) return this.kill();
        this.win = openOverlay({
          kind: "window", key: "perchd-popup", width: 0.9, height: 0.9,
          layout: { type: "block", content: { terminal: this.address } },
        });
        // Give perchd the keyboard, a few times while things settle.
        for (const ms of [0, 100, 250, 500]) {
          await cx.sleep(ms);
          if (this.gone) return;
          if (focused()?.terminal !== this.address) { try { run("pane.focus", { terminal: this.address }); } catch {} }
        }
        // Wait for it to show up in the core's list, then for it to end.
        const alive = () => terminals().some((t) => t.address === this.address);
        for (let i = 0; i < 20 && !alive(); i++) await cx.sleep(100);
        while (!this.gone && alive()) await cx.sleep(300);
      } catch (err) {
        notify({ title: "perchd popup failed", body: String(err?.message ?? err), level: "error" });
      }
      if (!this.gone) closeOverlay(props().overlay);
    });
  }

  kill() {
    if (this.address) exec("hc", ["kill", this.address]).catch(() => {});
  }

  // Runs when this overlay goes (Alt+P again, or the app quits): end perchd, close its window.
  async close(cx) {
    this.gone = true;
    if (this.win) { try { closeOverlay(this.win); } catch {} }
    if (this.address) { try { await exec("hc", ["kill", this.address]); } catch {} }
  }

  render() {
    return div();
  }
}
