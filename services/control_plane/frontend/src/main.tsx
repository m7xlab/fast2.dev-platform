import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import { App } from "@/App";
import { queryClient } from "@/lib/queryClient";
import { useUi } from "@/stores/ui";

// Font self-hosting — loads woff2 files at build time via Vite's bundler.
// Inter is the brandbook-recommended UI body font (regular + medium).
// Share Tech Mono is the brand wordmark font.
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/share-tech-mono/400.css";
import "@fontsource/source-serif-4/400.css";
import "@fontsource/source-serif-4/600.css";

import "@/styles/globals.css";

// Polyfill regeneratorRuntime for the legacy react-table v7
// imported by the F2DQ SPA. ``react-table@7`` was published as
// ES5-with-generators and references the global
// ``regeneratorRuntime`` symbol without importing it. Modern
// browsers have native async/await but don't expose the runtime
// helper, so the SPA's useAsyncDebounce hook crashes with
// ``ReferenceError: regeneratorRuntime is not defined``. The
// runtime polyfill is the recommended shim — it's a no-op on
// runtimes that already provide the symbol.
import "regenerator-runtime/runtime";

// The pre-paint inline script in index.html already set the
// ``data-theme`` attribute synchronously before any CSS loaded. We use
// this hook to keep the Zustand store in sync with whatever the inline
// script resolved (tone × light/dark) so the first React render reads
// the correct theme preference and tone without flashing the default.
(function initTheme() {
  try {
    const attr = document.documentElement.getAttribute("data-theme") || "";
    const tone = document.documentElement.getAttribute("data-tone") || "mist";
    const prefRaw =
      window.localStorage.getItem("f2d.themePreference") || "system";
    const pref =
      prefRaw === "light" || prefRaw === "dark" || prefRaw === "system"
        ? prefRaw
        : "system";
    const isDark = attr.endsWith("-dark");
    useUi.setState({
      tone,
      themePreference: pref,
      effectiveTheme: isDark ? "dark" : "light",
    });
  } catch (err) {
    // localStorage may be unavailable in private mode; fall back to defaults.
    console.warn("theme init failed", err);
  }
})();

const root = document.getElementById("root");
if (!root) throw new Error("missing #root element");

// NOTE: We deliberately do NOT wrap in <StrictMode>. StrictMode double-invokes
// effects in development; combined with React's Profiler it emits
//   "Cannot read properties of undefined (reading 'startTime')"
// warnings from et.reportAllChanges when a child unmounts mid-measure. The
// control-plane has no use case for the dev double-invoke, and the noise
// pollutes QA console output.
createRoot(root).render(
  <QueryClientProvider client={queryClient}>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </QueryClientProvider>,
);
