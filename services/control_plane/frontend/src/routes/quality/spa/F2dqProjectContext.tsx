/**
 * Project context for the F2DQ SPA.
 *
 * The f2dq SPA's helpers.ts exports bare filenames
 * (``overview.json``, ``dbt_manifest.json``, …) that the
 * ``Dashboard.tsx`` fetches with ``fetch('overview.json')``. Those
 * fetches resolve relative to the SPA's mount point, which inside
 * the control-plane is ``/f2dq/<name>/spa/`` — so ``overview.json``
 * would resolve to ``/f2dq/<name>/spa/overview.json``.
 *
 * This module lets ``helpers.ts`` know the project name and the
 * API base URL. We use the Vite-style ``import.meta.env`` if set
 * (so a standalone build of the SPA at
 * ``/f2dq/<name>/spa/`` knows to call ``/api/f2dq/projects/<name>``
 * directly), and fall back to the ``/api/f2dq/projects/<name>/``
 * prefix otherwise.
 *
 * The actual rewrite of ``fetch('overview.json')`` → ``fetch(API
 * base + 'overview.json')`` happens in
 * ``utils/fetchWithBase.ts`` which is patched in below.
 */
import { createContext, useContext, useMemo, type ReactNode } from "react";

export interface F2dqProjectInfo {
  /** The project name as registered in the QualityProject table. */
  name: string;
  /** Base URL for the per-project artefacts. */
  artefactBase: string;
}

const F2dqProjectContext = createContext<F2dqProjectInfo | null>(null);

export interface F2dqProjectProviderProps {
  name: string;
  children: ReactNode;
}

export function F2dqProjectProvider({
  name,
  children,
}: F2dqProjectProviderProps) {
  const info = useMemo<F2dqProjectInfo>(
    () => ({
      name,
      artefactBase: `/api/f2dq/projects/${encodeURIComponent(name)}`,
    }),
    [name],
  );
  return (
    <F2dqProjectContext.Provider value={info}>
      {children}
    </F2dqProjectContext.Provider>
  );
}

export function useF2dqProject(): F2dqProjectInfo {
  const ctx = useContext(F2dqProjectContext);
  if (!ctx) {
    throw new Error(
      "useF2dqProject must be called inside <F2dqProjectProvider>.",
    );
  }
  return ctx;
}
