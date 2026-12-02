// perchd hub as a popup that stays running. keys.json: "alt-p": "mod.open:perchd".
//
// One hub runs in a herdr-core terminal labelled perchd.hub=1 (no space, no tab: --no-parent and no
// herdr.* labels), started once with `perchd --popup --resident --client herdr-app`. Opening this mod
// shows that terminal as a peek (the only view that gives a terminal the keyboard); if none runs, it
// starts one first. The mod's own overlay is an invisible 2 px window that stays open while the peek
// shows the hub, so Alt+P again (mod.open toggles) closes it and close() closes the peek. q or Enter
// after a jump in the hub close the peek from inside (`herdr-app do overlay.close`); the overlay sees
// the keyboard leave the hub and closes itself. The hub keeps running hidden; `perchd stop` ends it.

import { View, div } from "gpui-kit";
import { hc, home, closeOverlay, props, terminals, focused, run, notify, checking } from "herdr";

const LABEL = "perchd.hub";

export default class Perchd extends View {
  init(_props, cx) {
    if (checking()) return;
    this.hub = null;   // the hub's terminal address
    this.gone = false; // this overlay is closing
    this.done = false; // the peek is already gone: close() leaves it alone
    cx.spawn(async (cx) => {
      try {
        let addr = this.findHub();
        if (!addr) {
          const r = await hc(["run", "--bg", "--json", "--no-parent", "--rm",
            "--label", `${LABEL}=1`, "--cwd", home(),
            "--", `${home()}/.local/bin/perchd`, "--popup", "--resident", "--client", "herdr-app"]);
          try { addr = JSON.parse(r.stdout).address; } catch { addr = null; }
          if (!addr) throw new Error(`hc run failed: ${(r.stderr || r.stdout).trim()}`);
          for (let i = 0; i < 100 && !this.alive(addr); i++) await cx.sleep(20);
        }
        if (this.gone || !this.alive(addr)) return this.finish();
        this.hub = addr;
        run("terminal.peek", { terminal: addr });
        // Wait for the peek to take the keyboard, then until it gives it up (q, Enter, ✕, a click beside it).
        let seen = false;
        for (let i = 0; i < 40 && !this.gone && !seen; i++) { seen = this.hubFocused(); if (!seen) await cx.sleep(25); }
        while (seen && !this.gone && this.hubFocused()) await cx.sleep(150);
      } catch (err) {
        notify({ title: "perchd popup failed", body: String(err?.message ?? err), level: "error" });
      }
      this.finish();
    });
  }

  findHub() {
    const t = terminals().find((t) => t.labels?.[LABEL] === "1" && t.state !== "finished" && !t.address.includes("/"));
    return t ? t.address : null;
  }

  alive(addr) {
    return terminals().some((t) => t.address === addr && t.state !== "finished");
  }

  hubFocused() {
    return !!this.hub && focused()?.terminal === this.hub;
  }

  // The peek is gone (or never came): close this overlay without touching the hub.
  finish() {
    if (this.gone) return;
    this.done = true;
    closeOverlay(props().overlay);
  }

  // Runs when this overlay goes: Alt+P again (the peek still shows the hub: close it), our own finish(), or
  // app quit. The hub terminal keeps running.
  async close(_cx) {
    this.gone = true;
    if (!this.done && this.hubFocused()) {
      try { run("overlay.close"); } catch {}
    }
  }

  render() {
    return div();
  }
}
