import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw, ShieldAlert } from "lucide-react";
import { Button } from "@/components/Button";
import { api } from "@/lib/api";
import type { IframePillSpec } from "@/components/IframePill";
import { LoadingFrame } from "@/components/LoadingFrame";
import { useUi } from "@/stores/ui";

interface IframeSpec extends IframePillSpec {
  // Local alias kept so the file's existing route-binding types stay stable.
  group: string;
  theme_sync?: string | null;
}

const THEME_BRIDGE_PATH = "/_f2d/theme-bridge";
// Apps that follow the frame's light/dark mode: the frame's ``color-scheme``
// becomes their ``prefers-color-scheme``, so no bridge page is needed.
const FRAME_COLOR_SCHEME = "color-scheme";
const THEME_BRIDGE_TIMEOUT_MS = 2000;

function originOf(url: string): string | null {
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}

/**
 * Keeps an embedded app's stored theme in step with the control plane.
 *
 * Airbyte and DataHub keep light/dark in their own ``localStorage`` and
 * StackGres in its ``sgTheme`` cookie; none of them follow the system. A hidden iframe loads the bridge page on the app's
 * origin, which writes the theme key and posts the result back. The app is
 * shown once the bridge has answered (or timed out), and reloaded when a
 * later theme change actually altered the stored value.
 */
export function useThemeBridge(baseUrl: string, themeSync?: string | null) {
  const effectiveTheme = useUi((s) => s.effectiveTheme);
  const origin = themeSync && themeSync !== FRAME_COLOR_SCHEME ? originOf(baseUrl) : null;
  const bridgeSrc =
    origin && themeSync
      ? `${origin}${THEME_BRIDGE_PATH}?app=${encodeURIComponent(themeSync)}&mode=${effectiveTheme}`
      : null;
  const [readyFor, setReadyFor] = useState<string | null>(null);
  const ready = bridgeSrc === null || readyFor === origin;
  const [reloadKey, setReloadKey] = useState(0);
  const readyRef = useRef(ready);
  readyRef.current = ready;

  useEffect(() => {
    if (!bridgeSrc || !origin) return;
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== origin) return;
      const data = event.data as { type?: string; mode?: string; changed?: boolean } | null;
      if (!data || data.type !== "f2d-theme-bridge" || data.mode !== effectiveTheme) return;
      if (readyRef.current && data.changed) setReloadKey((k) => k + 1);
      setReadyFor(origin);
    };
    window.addEventListener("message", onMessage);
    const timer = window.setTimeout(() => setReadyFor(origin), THEME_BRIDGE_TIMEOUT_MS);
    return () => {
      window.removeEventListener("message", onMessage);
      window.clearTimeout(timer);
    };
  }, [bridgeSrc, origin, effectiveTheme]);

  return { bridgeSrc, ready, reloadKey };
}

export function ThemeBridgeFrame({ src }: { src: string | null }) {
  if (!src) return null;
  return (
    <iframe
      key={src}
      title="theme bridge"
      src={src}
      className="hidden"
      aria-hidden="true"
      tabIndex={-1}
      sandbox="allow-scripts allow-same-origin"
      referrerPolicy="no-referrer"
    />
  );
}

const SINGLE_SESSION_PATHS = new Set(["/data-modeling"]);

type LockState = "pending" | "held" | "busy" | "lost";

function useSingleSession(name: string | null) {
  const [state, setState] = useState<LockState>(name ? "pending" : "held");
  const releaseRef = useRef<(() => void) | null>(null);

  const acquire = (steal: boolean) => {
    if (!name || !navigator.locks) {
      setState("held");
      return;
    }
    navigator.locks
      .request(name, steal ? { steal: true } : { ifAvailable: true }, (lock) => {
        if (!lock) {
          setState("busy");
          return undefined;
        }
        setState("held");
        return new Promise<void>((resolve) => {
          releaseRef.current = resolve;
        });
      })
      .catch(() => setState("lost"));
  };

  useEffect(() => {
    acquire(false);
    return () => releaseRef.current?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name]);

  return { state, takeOver: () => acquire(true) };
}

function SingleSessionGate({ spec }: { spec: IframeSpec }) {
  const lockName = SINGLE_SESSION_PATHS.has(spec.path) ? `f2d-session:${spec.path}` : null;
  const { state, takeOver } = useSingleSession(lockName);
  if (state === "held") return <EmbeddedApp spec={spec} />;
  if (state === "pending") return null;
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-12 text-center">
      <ShieldAlert className="h-8 w-8 text-muted-foreground" />
      <h2 className="text-base font-medium">
        {state === "busy" ? `${spec.title} is already open in another tab` : `${spec.title} was opened in another tab`}
      </h2>
      <p className="max-w-md text-sm text-muted-foreground">
        Only one {spec.title} session per browser is allowed, so edits in one window can't overwrite another.
      </p>
      <Button size="sm" onClick={takeOver}>Use here</Button>
    </div>
  );
}

function EmbeddedApp({ spec }: { spec: IframeSpec }) {
  const { bridgeSrc, ready, reloadKey } = useThemeBridge(spec.base_url, spec.theme_sync);
  const effectiveTheme = useUi((s) => s.effectiveTheme);
  const colorScheme = spec.theme_sync === FRAME_COLOR_SCHEME ? effectiveTheme : undefined;
  return (
    <>
      <ThemeBridgeFrame key={bridgeSrc ?? "none"} src={bridgeSrc} />
      <LoadingFrame
        title={spec.title}
        src={ready ? spec.base_url : undefined}
        reloadKey={reloadKey}
        openUrl={spec.base_url}
        style={colorScheme ? { colorScheme } : undefined}
        allow="clipboard-read; clipboard-write; fullscreen"
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals"
        referrerPolicy="no-referrer"
      />
    </>
  );
}

/**
 * Renders an iframe for an external platform that the control plane embeds.
 *
 * The floating pill that used to sit over the iframe (top-right
 * corner) has been moved INTO the control-plane topbar. It now lives in
 * `AppShell.tsx` next to the breadcrumb / search / avatar, mounted via the
 * `<IframePill spec={...} />` component. Keeping it here was the original
 * design but it overlapped the embedded apps' own chrome (Airbyte's
 * "Connections / Sources / Destinations / Builder / Workspace settings"
 * row at top-right of its own toolbar). Moving it into the topbar:
 *
 *  - Gives the embedded app its full vertical space back (no ~56px header
 *    on top of the iframe anymore).
 *  - Eliminates the visual collision with embedded apps' own top buttons.
 *  - Makes the pill dynamic: AppShell derives the active spec from
 *    `useLocation().pathname` and the same `/api/iframes/specs` query, so
 *    every iframe route (data-replication, data-modeling, etc.) renders
 *    its own correct title/hint/base-url without code duplication.
 *
 * Behaviour notes:
 *  - The spec query is still fetched here (cached under the same key as
 *    AppShell) so we can show a "Not authorised" fallback for unknown paths
 *    and trigger the auto-open-in-new-tab behaviour for external entries.
 *  - The "expanded" tray preference (key `f2d.iframe.tray.expanded`) is
 *    owned by `IframePill` now — same key, same UX.
 *  - `loading="lazy"` keeps the iframe from competing with first paint.
 */
export function IframePage({ path }: { path: string }) {
  const specs = useQuery({
    queryKey: ["iframe-specs"],
    queryFn: () => api.get<IframeSpec[]>("/api/iframes/specs"),
    staleTime: 5 * 60 * 1000,
  });
  const spec = specs.data?.find((s) => s.path === path);
  const redirectedRef = useRef(false);

  // Legacy bookmark to an external SPA path: leave the control plane.
  // Sidebar uses a plain ``<a target="_blank">`` to the absolute URL instead.
  useEffect(() => {
    if (spec?.external && spec.base_url && !redirectedRef.current) {
      redirectedRef.current = true;
      window.location.replace(spec.base_url);
    }
  }, [spec?.external, spec?.base_url]);

  if (specs.isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <RefreshCw className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (!spec) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-12 text-center">
        <ShieldAlert className="h-8 w-8 text-muted-foreground" />
        <h2 className="text-base font-medium">Not authorised</h2>
        <p className="max-w-md text-sm text-muted-foreground">
          Your account is signed in, but this route is gated behind a
          platform group. Ask a workspace admin to grant you access.
        </p>
        <Button asChild variant="outline" size="sm">
          <a href="/">Back to home</a>
        </Button>
      </div>
    );
  }

  // Full-bleed iframe only; the pill lives in the topbar via AppShell.
  // Ditched the `min-height: -1px` hack. That workaround let
  // Chrome render the iframe, but the negative value propagated into SVG
  // <rect height="-1"/> attributes inside embedded apps (Airbyte's charts
  // use SVG), which threw ``<rect> attribute height: A negative value is
  // not valid. ("-1")`` in the console. The flex chain below is the
  // correct layout: the wrapper fills the parent flex container, the
  // iframe lives in a ``flex-1 min-h-0`` cell so it can shrink to any
  // height, and the iframe itself is full-size block-level with no
  // negative values anywhere.
  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      {/* Hardened sandbox + no-referrer so external apps that embed auth
          flows (e.g. DataHub's SSO redirect chain) keep working inside
          the SPA. Setting them explicitly also future-proofs against
          DataHub's reverse-proxy tightening its X-Frame-Options / CSP
          (which would otherwise silently blank the iframe). */}
      <SingleSessionGate key={spec.path} spec={spec} />
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Custom iframe mounts registered via /admin/iframe-sites.  */
/* Driven by /api/insights/specs (which merges IFRAMES + IframeSite   */
/* rows from Postgres). Mounted on /i/:slug so the SPA doesn't collide */
/* with hard-coded sidebar routes.                                     */
/* ------------------------------------------------------------------ */

interface CustomInsightsSpec {
  path: string;
  title: string;
  group: string;
  base_url: string;
  hint: string | null;
  external: boolean;
  module_key: string | null;
  source: "built-in" | "custom";
  order: number;
  icon: string | null;
  required_groups?: string[];
}

export function IframePageForCustom() {
  const { pathname } = useLocation();
  const redirectedRef = useRef(false);
  const specs = useQuery({
    queryKey: ["insights-specs"],
    queryFn: () => api.get<CustomInsightsSpec[]>("/api/insights/specs"),
    staleTime: 5 * 60 * 1000,
  });
  const spec = specs.data?.find((s) => s.path === pathname);

  useEffect(() => {
    if (spec?.external && spec.base_url && !redirectedRef.current) {
      redirectedRef.current = true;
      // Custom external bookmarks: open destination; stay on CP shell.
      window.open(spec.base_url, "_blank", "noopener,noreferrer");
    }
    return undefined;
  }, [spec?.external, spec?.base_url]);

  if (specs.isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <RefreshCw className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (!spec) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-12 text-center">
        <ShieldAlert className="h-8 w-8 text-muted-foreground" />
        <h2 className="text-base font-medium">Not authorised</h2>
        <p className="max-w-md text-sm text-muted-foreground">
          Your account does not have access to this custom iframe site.
          The site may have been deleted or disabled by the platform
          admin.
        </p>
        <Button asChild variant="outline" size="sm">
          <a href="/">Back to home</a>
        </Button>
      </div>
    );
  }

  if (spec.external) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 p-12 text-center">
        <h2 className="text-base font-medium">{spec.title}</h2>
        <p className="max-w-md text-sm text-muted-foreground">
          This is an external bookmark. It opens in a new browser tab
          rather than an in-app iframe.
        </p>
        <Button asChild size="sm">
          <a href={spec.base_url} target="_blank" rel="noopener noreferrer">
            Open {spec.title}
          </a>
        </Button>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      <LoadingFrame
        title={spec.title}
        src={spec.base_url}
        openUrl={spec.base_url}
        allow="clipboard-read; clipboard-write; fullscreen"
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals"
        referrerPolicy="no-referrer"
      />
    </div>
  );
}