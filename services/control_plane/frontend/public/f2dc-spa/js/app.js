/* f2dc SPA — entry point.

   Three tiers, one-way dependency (ui → service → data):
     data.js     loads + normalizes the project data dict.
     service.js  pure domain logic over that dict (no DOM).
     ui/         all DOM rendering (dom.js primitives, ui.js renderer, overlays.js).

   This entry is the only place the three meet: load the data, hand it to the
   service tier, then boot the ui. Loaded as a native ES module (no build step).
   The vendored libs (MiniSearch, marked) and the React Flow graph bundle remain
   classic scripts that set globals, which the modules read directly.

   Hosted mode: the control-plane app sets window.f2dcSpaHosted, mounts the
   shell markup first, then calls the exported start() itself (so the SPA can be
   re-booted into a fresh shell after a rebuild). Standalone use keeps the
   upstream auto-boot behaviour. */

import { loadData } from "./data/data.js";
import * as svc from "./service/service.js";
import { boot } from "./ui/ui.js";

export function start() {
  return loadData().then(function (data) {
    svc.init(data);
    boot();
    return data;
  });
}

if (!window.f2dcSpaHosted) start();
