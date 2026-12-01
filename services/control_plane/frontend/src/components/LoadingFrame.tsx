import { useEffect, useState, type IframeHTMLAttributes } from "react";
import { ExternalLink, Loader2 } from "lucide-react";

const SLOW_AFTER_MS = 8000;

interface LoadingFrameProps extends IframeHTMLAttributes<HTMLIFrameElement> {
  title: string;
  /** Not set while something must finish before the frame may load. */
  src?: string;
  /** Changing it reloads the frame and shows the loader again. */
  reloadKey?: number | string;
  /** Link offered when loading is slow; omit for apps without their own URL. */
  openUrl?: string;
  /** Replaces the default wrapper classes, for frames shown inside a card. */
  wrapperClassName?: string;
}

/**
 * An embedded app with a loading state.
 *
 * Embedded services can take 5–15 seconds to answer. Until the frame reports
 * its first load the user sees a spinner with the service name instead of an
 * empty container, and after a few seconds a note that it is still coming.
 */
export function LoadingFrame({
  title,
  src,
  reloadKey,
  openUrl,
  wrapperClassName,
  className,
  ...frameProps
}: LoadingFrameProps) {
  const [loaded, setLoaded] = useState(false);
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    setLoaded(false);
    setSlow(false);
    const timer = window.setTimeout(() => setSlow(true), SLOW_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [src, reloadKey]);

  return (
    <div className={wrapperClassName ?? "relative min-h-0 flex-1"}>
      {src && (
        <iframe
          key={reloadKey}
          title={title}
          src={src}
          onLoad={() => setLoaded(true)}
          className={className ?? "absolute inset-0 block h-full w-full border-0"}
          {...frameProps}
        />
      )}
      {!loaded && (
        <div
          role="status"
          aria-live="polite"
          className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-background p-8 text-center"
        >
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          <p className="text-sm font-medium">Loading {title}…</p>
          {slow && (
            <>
              <p className="max-w-sm text-sm text-muted-foreground">
                This is taking longer than usual. The service is still responding, so it should appear shortly.
              </p>
              {openUrl && (
                <a
                  href={openUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
                >
                  Open {title} in a new tab
                  <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
