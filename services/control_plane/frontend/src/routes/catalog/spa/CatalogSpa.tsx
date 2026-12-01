/**
 * The f2dc catalog SPA — the upstream `dbdocs` vanilla-JS frontend (MIT,
 * datnguye/dbt-docs), vendored verbatim under `public/f2dc-spa/` and mounted
 * inside the control-plane shell. NOT a React re-implementation: the upstream
 * rendering code (`js/app.js` → data/service/ui tiers + the prebuilt React Flow
 * graph bundle) runs as-is and owns every pixel of the catalog UI.
 *
 * This component is only the host:
 *   1. renders the upstream `index.html` shell markup (same ids/classes),
    10| *   2. loads the vendored CSS + classic scripts (MiniSearch, marked, graph),
 *   3. sets the window bridges (data URLs, API-tree URL, theme),
 *   4. calls the vendored `app.js` entry's `start()`.
 *
 * Data contract (unchanged from upstream): ONE external gzip payload fetched
 * from `/api/f2dc/projects/<n>/data.gz` (`window.f2dcSpaData`), decompressed
 * in-browser with `DecompressionStream`, plain-JSON fallback to `/data`.
 * Routing is the upstream hash router (#/overview, #/dag, #/erd, #/node/<id>,
 * #/health, #/about); search is the upstream MiniSearch + "/" hotkey.
 *
 * Theming: `public/f2dc-spa/css/style.css`'s upstream variable blocks were
 * replaced by the fast2.dev token bridge in `src/styles/globals.css` (scoped on
 * `.f2dc-spa`), so colours come from the host's 20-tone × light/dark kit while
 * layout/structure stays upstream. The host has no in-SPA theme toggle — the
 * catalog follows the console theme via `window.f2dcSpaTheme` (mirrors the
 * `useUi` store) and the `[data-theme]` attribute on <html>.
 *
 * Hosted shell deltas vs upstream markup (user-requested topbar/footer
 * polish): the topbar keeps ONLY `div.search-wrap > input#search`; brand,
 * "Generated …" chip, repo link and theme toggle are gone. `#site-footer`
 * hosts the f2dc sidebar meta block (last run / CI update / counts / path)
 * instead of the upstream About + copyright rows.
 */
import { useEffect, useRef, useState } from "react";
import { Clock, CheckCircle2, GitBranch, Terminal } from "lucide-react";
import { useUi } from "@/stores/ui";
import { formatDateRelative } from "@/lib/utils";

const CSS_ASSETS = [
  "f2dc-spa/css/icons.css",
  "f2dc-spa/css/style.css",
  "f2dc-spa/graph/index.css",
];

const VENDOR_SCRIPTS = [
  "f2dc-spa/vendor/minisearch.min.js",
  "f2dc-spa/vendor/marked.min.js",
  "f2dc-spa/graph/index.js",
];

function assetUrl(rel: string): string {
  return `${import.meta.env.BASE_URL}${rel}`;
}

function ensureStyles(): void {
  for (const rel of CSS_ASSETS) {
    const href = assetUrl(rel);
    if (document.querySelector(`link[data-f2dc-spa][href="${href}"]`)) continue;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    link.setAttribute("data-f2dc-spa", "");
    document.head.appendChild(link);
  }
}

function loadScript(src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const el = document.createElement("script");
    el.src = src;
    el.async = false;
    el.onload = () => resolve();
    el.onerror = () => reject(new Error(`f2dc SPA: failed to load ${src}`));
    document.head.appendChild(el);
  });
}

let vendorPromise: Promise<void> | null = null;
function ensureVendorScripts(): Promise<void> {
  if (!vendorPromise) {
    vendorPromise = VENDOR_SCRIPTS.reduce(
      (p, rel) => p.then(() => loadScript(assetUrl(rel))),
      Promise.resolve(),
    );
  }
  return vendorPromise;
}

/** Payload `metadata` subset shown in the sidebar meta block. */
interface PayloadMetadata {
  generated_at?: string;
  counts?: Record<string, number>;
}

/**
 * Project meta for the sidebar block — the same fields the f2dq sidebar meta
 * block reads, minus the schedule (f2dc has NONE: the catalog refreshes on
 * every CI sync + manual "Run now"). Shows the last build run (+ its trigger
 * source) and when the CI sync last refreshed the catalog.
 */
export interface CatalogSpaProjectMeta {
  path: string;
  column_count?: number;
  last_build_trigger?: string | null;
  last_ci_build_at?: string | null;
}

/**
 * Payload timestamps are UTC "YYYY-MM-DD HH:MM:SS" (no zone marker); parse
 * them as UTC so the relative time matches the console's clock.
 */
function parseGeneratedAt(raw: string | null | undefined): Date | null {
  if (!raw) return null;
  const iso = raw.includes("T") ? raw : raw.replace(" ", "T") + "Z";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function CatalogSpa({
  name,
  compact = false,
  project,
}: {
  name: string;
  compact?: boolean;
  project?: CatalogSpaProjectMeta;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const setThemePreference = useUi((s) => s.setThemePreference);
  const themePreference = useUi((s) => s.themePreference);
  const effectiveTheme = useUi((s) => s.effectiveTheme);
  const [payloadMeta, setPayloadMeta] = useState<PayloadMetadata | null>(null);

  // Keep the injected theme bridge in sync with the app's theme store so the
  // catalog renders light/dark with the rest of the console (the token bridge
  // follows [data-theme] on <html>; the vendored toggle button is gone).
  useEffect(() => {
    (window as unknown as Record<string, unknown>).f2dcSpaTheme = {
      theme: effectiveTheme,
      preference: themePreference,
      toggle: () => {
        const cur = (
          useUi as unknown as {
            getState: () => { themePreference: string };
          }
        ).getState().themePreference;
        setThemePreference(
          (cur === "dark" ? "light" : "dark") as "light" | "dark",
        );
      },
    };
  }, [effectiveTheme, themePreference, setThemePreference]);

  useEffect(() => {
    const host = hostRef.current;
    // StrictMode double-invokes effects; boot once per shell element. A real
    // remount (key change after a rebuild) gets a fresh element → re-boots.
    if (!host || (host as unknown as { _f2dcStarted?: boolean })._f2dcStarted) {
      return;
    }
    (host as unknown as { _f2dcStarted?: boolean })._f2dcStarted = true;

    const base = `/api/f2dc/projects/${encodeURIComponent(name)}`;
    const w = window as unknown as Record<string, unknown>;
    w.f2dcSpaHosted = true;
    w.f2dcSpaData = { gzUrl: `${base}/data.gz`, jsonUrl: `${base}/data` };
    w.f2dcSpaApiUrl = `${base}/api/v1/`;

    ensureStyles();
    const entry = assetUrl("f2dc-spa/js/app.js");
    ensureVendorScripts()
      .then(() => import(/* @vite-ignore */ entry))
      .then((mod: { start: () => Promise<{ metadata?: PayloadMetadata } | void> }) =>
        mod.start(),
      )
      .then((data) => {
        if (data && data.metadata) setPayloadMeta(data.metadata);
      })
      .catch((err) => console.error("f2dc SPA boot failed", err));
  }, [name]);

  const counts = payloadMeta?.counts ?? {};
  const generatedRaw = payloadMeta?.generated_at ?? null;
  const generatedDate = parseGeneratedAt(generatedRaw);

  return (
    <div className={compact ? "flex-1 min-h-[480px]" : "h-[calc(100vh-20rem)] min-h-[560px]"}>
      {/* The upstream `index.html` shell, minus the topbar chrome the host
          removed (brand / generated chip / repo link / theme toggle): the
          topbar keeps ONLY the search box, pinned left. Owned by the SPA
          once boot() runs. */}
      <div ref={hostRef} className="f2dc-spa">
        <header className="topbar">
          <div className="search-wrap">
            <input
              id="search"
              type="search"
              role="combobox"
              aria-label="Search"
              aria-expanded="false"
              aria-controls="search-results"
              aria-autocomplete="list"
              autoComplete="off"
              placeholder="Search models, columns, tags…"
            />
            <div
              id="search-results"
              className="search-results"
              role="listbox"
              aria-label="Search results"
              hidden
            />
            <div
              id="search-status"
              className="visually-hidden"
              role="status"
              aria-live="polite"
            />
          </div>
        </header>

        <div className="layout">
          <div className="sidebar-col">
            <nav id="sidebar" className="sidebar" aria-label="Catalog navigation" />
            {/* ─── project meta (last run / CI update / counts / path) ────
                f2dc counterpart of the f2dq sidebar meta block
                (data-dev-hint="f2dq-sidebar-meta" in QualityProjectDetail).
                No SCHEDULE row — f2dc has no schedule (the catalog
                refreshes on every CI sync + manual "Run now"). */}
            <footer id="site-footer" className="site-footer">
              <div
                className="hidden space-y-2 border-t border-sidebar-border bg-sidebar/60 p-3 text-xs lg:block"
                data-dev-hint="f2dc-sidebar-meta"
              >
                <MetaRow icon={Clock} label="Last run">
                  <span className="text-sidebar-foreground">
                    {formatDateRelative(generatedDate)}
                    {project?.last_build_trigger
                      ? ` (${project.last_build_trigger})`
                      : ""}
                  </span>
                  {generatedRaw && (
                    <span className="block font-mono text-[10px] text-sidebar-foreground">
                      {generatedRaw}
                    </span>
                  )}
                </MetaRow>
                <MetaRow icon={GitBranch} label="Last CI update">
                  <span className="text-sidebar-foreground">
                    {formatDateRelative(
                      parseGeneratedAt(project?.last_ci_build_at),
                    )}
                  </span>
                  {project?.last_ci_build_at && (
                    <span className="block font-mono text-[10px] text-sidebar-foreground">
                      {project.last_ci_build_at.replace("T", " ").slice(0, 16)}
                    </span>
                  )}
                </MetaRow>
                <MetaRow icon={CheckCircle2} label="Counts">
                  <span className="flex flex-wrap items-center gap-2 text-sidebar-foreground">
                    <span>
                      <b>{counts.model ?? 0}</b>{" "}
                      <span className="text-sidebar-foreground">models</span>
                    </span>
                    <span>
                      <b>{counts.source ?? 0}</b>{" "}
                      <span className="text-sidebar-foreground">sources</span>
                    </span>
                    <span>
                      <b>{project?.column_count ?? 0}</b>{" "}
                      <span className="text-sidebar-foreground">columns</span>
                    </span>
                    <span>
                      <b>{counts.test ?? 0}</b>{" "}
                      <span className="text-sidebar-foreground">tests</span>
                    </span>
                  </span>
                </MetaRow>
                <MetaRow icon={Terminal} label="Path">
                  <span className="block break-all font-mono text-[10px] text-sidebar-foreground">
                    {project?.path ?? "—"}
                  </span>
                </MetaRow>
              </div>
            </footer>
            <button
              id="nav-collapse"
              className="nav-collapse"
              title="Hide navigation"
              aria-label="Hide navigation"
              aria-expanded="true"
            >
              <span className="ic ic--panel-collapse" style={{ fontSize: 16 }} />
            </button>
          </div>
          <button
            id="nav-reopen"
            className="nav-reopen"
            title="Show navigation"
            aria-label="Show navigation"
          >
            <span className="ic ic--panel-expand" style={{ fontSize: 18 }} />
          </button>
          <div id="nav-overlay" className="nav-overlay" hidden />
          <main id="app" className="content" tabIndex={-1} />
        </div>

        <div id="toast-region" role="status" aria-live="polite" aria-atomic="false" />
      </div>
    </div>
  );
}

/**
 * One row of project meta in the sidebar block — same markup/styling as the
 * f2dq `MetaRow` in QualityProjectDetail.tsx (tiny uppercase label, stacked
 * rows, `text-sidebar-*` tokens so it reads as part of the sidebar).
 */
function MetaRow({
  icon: Icon,
  label,
  children,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-2">
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sidebar-foreground" />
      <div className="min-w-0 flex-1">
        <p className="text-[10px] font-semibold uppercase tracking-wider text-sidebar-foreground">
          {label}
        </p>
        <div className="text-[11px]">{children}</div>
      </div>
    </div>
  );
}
