/**
 * F2dq SPA mount — renders the f2dq SPA for a given project.
 *
 * The f2dq SPA uses a ``HashRouter`` for its own
 * routes (``#/alerts``, ``#/graph``, ``#/tables``, …) so they live
 * in the URL fragment and never collide with the control-plane's
 * own router.  The project ``name`` is handed to the inner SPA via
 * a React context — every fetch helper prefixes the API URL with it.
 *
 * Two mount styles are supported:
 *
 * 1. **Standalone route** (``/f2dq/:name/spa/*``) — the name comes
 *    from ``useParams``.  Kept so a deep link to the full SPA still
 *    works.
 * 2. **Inline tab mount** (the themed shell's left rail) — the name
 *    is passed as a prop because the surrounding route is
 *    ``/f2dq/:name?tab=<id>`` and ``useParams`` inside this
 *    component would otherwise resolve to an empty string (there is
 *    no ``:name`` segment below the mount point).  Passing it
 *    explicitly is what makes the artefact fetches resolve.
 *
 * If the inline mount discarded the ``name`` prop, ``useParams`` would
 * return ``""``, every ``fetch('/api/f2dq/projects//overview')`` would
 * 404 and every SPA tab would render empty.
 */
import { useParams } from "react-router-dom";
import { F2dqProjectProvider } from "./F2dqProjectContext";
import F2dqSpaInner from "./F2dqSpaInner";

export interface SpaProps {
  /**
   * Project name as registered in the QualityProject table.  Required
   * for the inline (left-rail) mount; optional for the standalone
   * ``/f2dq/:name/spa/*`` route where it is read from the params.
   */
  name?: string;
}

export function Spa({ name: nameProp }: SpaProps) {
  const params = useParams<{ name?: string }>();
  const name = nameProp ?? params.name ?? "";
  return (
    <F2dqProjectProvider name={name}>
      <F2dqSpaInner />
    </F2dqProjectProvider>
  );
}