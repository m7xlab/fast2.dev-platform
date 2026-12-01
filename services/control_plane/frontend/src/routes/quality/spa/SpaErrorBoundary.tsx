/**
 * Minimal ErrorBoundary for the F2DQ SPA.
 *
 * The f2dq SPA Dashboard has historically thrown during
 * render (null graph, undefined macros map, nested-router context
 * mismatches) and that previously left the whole page blank with
 * only a console error. This component renders the error in-page
 * with a "Reload" button so the user always sees what actually
 * broke instead of a black screen.
 */
import { Component, type ReactNode } from "react";

interface Props {
  children: ReactNode;
}
interface State {
  err: Error | null;
}

export class SpaErrorBoundary extends Component<Props, State> {
  state: State = { err: null };

  static getDerivedStateFromError(err: Error): State {
    return { err };
  }

  componentDidCatch(err: Error, info: { componentStack?: string }) {
    // eslint-disable-next-line no-console
    console.error("[f2dq-spa-error-boundary]", err, info.componentStack);
  }

  render() {
    if (this.state.err) {
      const e = this.state.err as Error & { cause?: unknown };
      return (
        <div
          className="m-4 rounded border border-destructive/40 bg-destructive/10 p-4 font-mono text-xs text-destructive"
          data-dev-hint="f2dq-spa-error"
        >
          <div className="mb-2 text-sm font-semibold uppercase tracking-wide">
            F2DQ SPA crashed
          </div>
          <pre className="whitespace-pre-wrap break-words">
            {`name:    ${e.name}
message: ${e.message}
cause:   ${e.cause ? String(e.cause) : "none"}
toString: ${String(e)}

stack:
${e.stack?.substring(0, 2500) || "no stack"}`}
          </pre>
          <button
            type="button"
            onClick={() => window.location.reload()}
            className="mt-3 rounded border border-destructive/40 px-2 py-1 text-foreground"
          >
            Reload
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
