import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp, ExternalLink, X } from "lucide-react";

/**
 * Shape we need from `/api/iframes/specs`. Kept here so the component can be
 * reused in any layout without pulling in the full IframePage deps.
 */
export interface IframePillSpec {
  path: string;
  title: string;
  group?: string;
  base_url: string;
  /** When true, the iframe was rendered as a "real" external link — see IframePage. */
  external?: boolean;
  hint?: string;
  order?: number;
}

const EXPANDED_STORAGE_KEY = "f2d.iframe.tray.expanded";

function readExpandedPref(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(EXPANDED_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/**
 * Inline pill rendered INSIDE the control-plane topbar (`<header class="h-14 ...">`).
 *
 * Replaces the previous "floating over the iframe" pill that
 * overlapped the embedded apps' own chrome (e.g. Airbyte's
 * "Connections / Sources / Destinations / Builder / Workspace settings"
 * row at the top-right of its own toolbar). By moving the pill into the
 * topbar (above the iframe, not on top of it) the embedded apps get the
 * full vertical space back AND the pill can no longer collide with their
 * internal navigation.
 *
 * The pill is rendered as a normal flex child of the topbar — not
 * `absolute` — so it participates in the header's flex layout. The
 * expanded tray (hint + base URL) drops below the pill via absolute
 * positioning relative to the pill itself.
 *
 * Behaviour notes:
 *  - `expanded` is persisted in localStorage under
 *    `f2d.iframe.tray.expanded` so user preference survives reloads.
 *  - The `Expand`/`Hide` toggle button announces state via `aria-expanded`.
 *  - External-link icon opens the underlying app in a new tab (the
 *    `base_url` is the same URL the iframe would load).
 *  - For external entries (which auto-open in a new tab when navigated),
 *    a Dismiss (X) button is shown so the user can close the SPA tab
 *    that just opened this route.
 */
export function IframePill({ spec }: { spec: IframePillSpec }) {
  const [expanded, setExpanded] = useState<boolean>(() => readExpandedPref());

  useEffect(() => {
    try {
      window.localStorage.setItem(EXPANDED_STORAGE_KEY, expanded ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, [expanded]);

  return (
    // `relative` so the expanded tray can anchor to the pill's right edge.
    // `inline-flex` so the pill slots into the topbar's flex row without
    // forcing a line break.
    <div
      className="relative inline-flex"
      data-testid="iframe-pill"
      data-active-path={spec.path}
    >
      <div className="inline-flex max-w-[360px] items-center gap-1 rounded-full border border-border/80 bg-background/90 px-1.5 py-1 shadow-sm backdrop-blur supports-[backdrop-filter]:bg-background/70">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          aria-label={expanded ? "Hide details" : "Show details"}
          data-testid="iframe-pill-toggle"
          className="inline-flex h-7 min-w-0 items-center gap-1.5 rounded-full px-2 text-xs font-medium text-foreground/90 transition-colors hover:bg-muted"
        >
          <span className="truncate">{spec.title}</span>
          {expanded ? (
            <ChevronUp className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          ) : (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          )}
        </button>
        <span aria-hidden className="h-4 w-px shrink-0 bg-border" />
        <a
          href={spec.base_url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open ${spec.title} in a new tab`}
          title={`Open ${spec.title} in a new tab`}
          className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-foreground/90 transition-colors hover:bg-muted"
        >
          <ExternalLink className="h-3.5 w-3.5" />
        </a>
        {spec.external && (
          <button
            type="button"
            onClick={() => window.close()}
            aria-label="Dismiss"
            title="Dismiss"
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      {expanded && (
        <div
          role="region"
          aria-label={`${spec.title} details`}
          data-testid="iframe-pill-tray"
          className="absolute top-[calc(100%+6px)] right-0 z-30 w-[360px] max-w-[calc(100vw-32px)] rounded-lg border border-border/80 bg-background/95 p-3 shadow-lg backdrop-blur supports-[backdrop-filter]:bg-background/85"
        >
          {spec.hint && (
            <p className="text-xs text-muted-foreground">{spec.hint}</p>
          )}
          <p className="mt-1 break-all font-mono text-[11px] text-foreground/80">
            {spec.base_url}
          </p>
          <a
            href={spec.base_url}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-2 inline-flex h-7 items-center gap-1 rounded-md border border-border bg-background px-2 text-[11px] font-medium text-foreground/90 transition-colors hover:bg-muted"
          >
            <ExternalLink className="h-3 w-3" />
            Open externally
          </a>
        </div>
      )}
    </div>
  );
}