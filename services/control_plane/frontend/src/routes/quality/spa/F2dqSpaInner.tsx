/**
 * F2DQ SPA inner — renders the themed f2dq SPA pages inside
 * the themed control-plane shell.
 *
 * This mounts the pages directly inside the control-plane's
 * outer ``BrowserRouter``, driving the active sub-page from the
 * outer URL's ``?tab=`` search param (e.g.
 * ``/f2dq/<name>?tab=tables`` renders ``<Tables />``). That keeps
 * the deep links bookmarkable, plays nicely with the back button,
 * and avoids the "two routers" invariant that crashed the SPA
 * when we tried nesting a ``HashRouter`` inside the control-plane's
 * ``BrowserRouter``.
 *
 * The bare-filename fetches (``fetch('overview.json')`` etc.) are
 * rewritten by ``useFetchArtefactPrefix`` below to the per-project
 * API base supplied by ``F2dqProjectProvider``.  The data
 * orchestrator (the part of the upstream ``Dashboard.tsx`` that
 * fetches the 6 JSON artefacts and pushes them into the
 * ``F2dqOverviewContext``) is re-implemented in
 * ``DashboardProviderBridge`` below so the inner pages keep
 * their context without the upstream's gray sidebar/header
 * chrome — that chrome is replaced by the themed control-plane
 * shell.
 */
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
// CRITICAL: React Flow's own stylesheet.
//
// The original SPA gets this transitively; our fork imports the
// React Flow JS but not its CSS. Without it ``.react-flow__node`` has
// no ``position: absolute`` and no width constraint, so every lineage
// node rendered as a full-width flat bar stacked on the next one —
// no edges, no clickable nodes. This is the single most load-bearing
// line in the embedded SPA.
//
// ``./App.tsx`` (which upstream uses as the router root) is NOT part
// of our render tree, so the stylesheets it imported were dead code
// too. They must be imported here, from a module that actually
// mounts. Do not remove, and do not "tidy" them into App.tsx.
import "reactflow/dist/style.css";
import "./index.css";
import Alerts from "./pages/Alerts";
import Tests from "./pages/Tests";
import Tables from "./pages/Tables";
import Macros from "./pages/Macros";
import Settings from "./pages/Settings";
import GraphView from "./pages/GraphView";
import { useF2dqProject } from "./F2dqProjectContext";
import { KNOWN_ARTEFACT_FILES } from "./utils/helpers";
import { SpaErrorBoundary } from "./SpaErrorBoundary";
import {
  F2dqOverviewContext,
  type OverviewData,
  type MetaData,
    type F2dqModelDetails,
  type TableSample,
  type MonitoredData,
  type DbtGraph,
  type TestData,
} from "./contexts/f2dqOverviewContext";
import {
  DBT_MANIFEST_FILE,
  METADATA_FILE,
  MONITORED_FILE,
  F2DQ_OVERVIEW_FILE,
  TABLE_SAMPLE_FILE,
  TEST_FILE,
} from "./utils/helpers";
import {
  formatDbtData,
  formatOverviewData,
  formatTestData,
  type RawOverviewData,
} from "./utils/dataFormat";

/**
 * Left-rail tab id → f2dq SPA page.
 *
 * The control-plane left rail uses product names (``lineage``,
 * ``tables``, ``tests``, ``macros``, ``settings``) while the
 * upstream SPA's own HashRouter uses ``graph``. Both spellings are
 * accepted here so a deep link from either side lands on the right
 * page — previously ``?tab=lineage`` was not in the map, so
 * ``SpaContent`` silently fell back to ``DEFAULT_TAB`` and the
 * user landed on Alerts with no indication why.
 */
const TAB_TO_PAGE = {
  // Themed-panel ids that route into the SPA
  lineage: GraphView,
  tables: Tables,
  tests: Tests,
  macros: Macros,
  settings: Settings,
  // Upstream HashRouter ids
  graph: GraphView,
  alerts: Alerts,
  overview: Alerts,
} as const;
type SpaTab = keyof typeof TAB_TO_PAGE;
const DEFAULT_TAB: SpaTab = "alerts";

/**
 * The 6 f2dq SPA fetches are bare filenames. This effect wraps
 * ``window.fetch`` so that a fetch of one of those filenames is
 * rewritten to the per-project API path. We do this only for the
 * ``GET`` requests against a relative URL ending in one of the
 * known artefact filenames; everything else (analytics, css,
 * anything absolute) passes through.
 */
function useFetchArtefactPrefix() {
  const { artefactBase } = useF2dqProject();
  useEffect(() => {
    const original = window.fetch.bind(window);
    const known = new Set<string>(KNOWN_ARTEFACT_FILES);
    // The SPA fetches ``fetch('overview.json')`` etc.; the
    // control-plane API serves them at the extensionless
    // ``/api/f2dq/projects/<name>/overview`` etc. (the .json suffix
    // is dropped in the router). Strip the suffix when the request
    // is one of the known artefact filenames.
    const stripJson = (filename: string) =>
      filename.endsWith(".json")
        ? filename.slice(0, -".json".length)
        : filename;
    const handler: typeof window.fetch = (input, init) => {
      if (typeof input === "string" && known.has(input)) {
        return original(`${artefactBase}/${stripJson(input)}`, init);
      }
      // Request objects also work; check url field if present.
      if (
        typeof input === "object" &&
        "url" in input &&
        typeof (input as Request).url === "string" &&
        known.has((input as Request).url)
      ) {
        const next = new Request(
          `${artefactBase}/${stripJson((input as Request).url)}`,
          input as Request,
        );
        return original(next, init);
      }
      return original(input, init);
    };
    window.fetch = handler;
    return () => {
      window.fetch = original;
    };
  }, [artefactBase]);
}

function initialOverview(): OverviewData {
  return {
    alerts: [],
    aggregated_models: new Map<string, F2dqModelDetails>(),
    graph: null,
    metaData: null,
    generated_at: "",
    tests: [],
    loading: true,
    dbtMapping: {},
    modelNodes: [],
    macrosOptions: [],
    macros: {},
    modelNodesDepends: {},
    macroModelUsedIn: {},
    macroDepends: {},
    runAts: {},
    testsObject: {},
    modelTestMapping: {},
    testNameMapping: {},
    tableSamples: new Map(),
    monitoredData: [],
    failedTests: {},
  };
}

/**
 * Re-implements the data-orchestrator half of the upstream
 * ``Dashboard.tsx``: fetch the 6 JSON artefacts, project them
 * into the shapes ``formatOverviewData`` / ``formatDbtData`` /
 * ``formatTestData`` expect, then push the result into
 * ``F2dqOverviewContext``.  This lets the inner pages (echarts
 * metric charts, dagre lineage, react-table alerts/tests/tables)
 * mount with the same context the upstream SPA used, but inside
 * the themed control-plane shell rather than the upstream's
 * standalone gray AppShell.
 */
/**
 * The orchestrator used ``Promise.all([...json()])``: a
 * single non-2xx response (or one artefact that hasn't been generated
 * yet) rejected the whole batch, so *every* downstream artefact was
 * thrown away and the SPA rendered empty. Worse, ``res.json()`` on a
 * 500 HTML body does not reject — it throws deep inside
 * ``formatDbtData``/``formatOverviewData``, which surfaced as
 * ``TypeError: Cannot convert undefined or null to object`` in
 * ``Object.entries`` with no indication which fetch was at fault.
 *
 * Each artefact is now fetched independently and failures degrade to
 * a safe default, so one missing file can never blank the page.
 */
async function fetchArtefact<T>(
  filename: string,
  fallback: T,
): Promise<T> {
  try {
    const res = await fetch(filename);
    if (!res.ok) {
      // eslint-disable-next-line no-console
      console.warn(
        `[f2dq-spa] ${filename} returned HTTP ${res.status}; using empty default`,
      );
      return fallback;
    }
    const text = await res.text();
    if (!text || text.trim() === "" || text.trim() === "null") return fallback;
    return JSON.parse(text) as T;
  } catch (e) {
    // eslint-disable-next-line no-console
    console.warn(`[f2dq-spa] ${filename} failed to load; using empty default`, e);
    return fallback;
  }
}

/**
 * Safe empty ``DbtGraph`` — a manifest that failed to load must still
 * satisfy the shape ``formatDbtData`` walks with ``Object.entries``,
 * otherwise the very crash we are guarding against comes back one
 * layer down.
 */
const EMPTY_GRAPH = {
  nodes: {},
  sources: {},
  macros: {},
  exposures: {},
  child_map: {},
  parent_map: {},
} as unknown as DbtGraph;

function DashboardProviderBridge({
  children,
}: {
  children: React.ReactNode;
}) {
  const [overview, setOverview] = useState<OverviewData>(initialOverview);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // Independent, fault-tolerant fetches — see ``fetchArtefact``.
        const [
          overviewData,
          graphData,
          testData,
          metadataData,
          monitoredData,
          samplesData,
        ] = await Promise.all([
          fetchArtefact<RawOverviewData[]>(F2DQ_OVERVIEW_FILE, []),
          fetchArtefact<DbtGraph>(DBT_MANIFEST_FILE, EMPTY_GRAPH),
          fetchArtefact<TestData[]>(TEST_FILE, []),
          fetchArtefact<MetaData | null>(METADATA_FILE, null),
          fetchArtefact<unknown[]>(MONITORED_FILE, []),
          fetchArtefact<unknown[]>(TABLE_SAMPLE_FILE, []),
        ]);
        if (cancelled) return;

        const {
          tests,
          failedTests,
          testsObject,
          runAts,
          modelTestMapping,
        } = formatTestData(testData);
        const metaData: MetaData | null = (metadataData as MetaData) ?? null;
        const {
          dbtMapping,
          modelNodes,
          macrosOptions,
          testNameMapping,
          modelNodesDepends,
          macros,
          macroModelUsedIn,
          macroDepends,
        } = formatDbtData(graphData, metaData?.project_dict?.name);
        const result = new Map<string, F2dqModelDetails>();
        for (const node of modelNodes) {
          result.set(node.value, {
            anomalies: new Map(),
            schemaChanges: [],
            metrics: { tableMetrics: new Map(), columnMetrics: new Map() },
            tableSchema: [],
            tests: [],
            failedTests: {},
            runAts: {},
            macros: {},
          });
        }
        const { aggregatedModels, alerts } = formatOverviewData(
          overviewData,
          result,
        );

        // The original Dashboard.tsx inlines the projection of
        // monitored.json and table_samples.json into ``MonitoredData[]``
        // and ``Map<string, TableSample>``. We replicate that here so
        // the inner pages get the same shape the upstream SPA produced.
        const tableSamplesData = new Map<string, TableSample>();
        const monitoredDataList: MonitoredData[] = [];
        if (Array.isArray(monitoredData)) {
          const parseField = <T,>(value: unknown, fallback: T): T => {
            if (value == null) return fallback;
            if (typeof value === "object") return value as T;
            if (typeof value === "string") {
              try {
                return (JSON.parse(value || "null") ?? fallback) as T;
              } catch {
                return fallback;
              }
            }
            return fallback;
          };
          for (let i = 0; i < monitoredData.length; i++) {
            const row = monitoredData[i] ?? {};
            let {
              anomaly_detector, columns, metrics, model, owners,
            } = row as {
              anomaly_detector: string | Record<string, unknown>;
              columns: string | string[] | null;
              metrics: string | Record<string, unknown>;
              model: string;
              owners: string | Record<string, unknown>;
              time_filter: string;
            };
            model = String(model ?? "").replaceAll('"', '');
            monitoredDataList.push({
              anomalyDetector: parseField(anomaly_detector, {}),
              columns: parseField<string[]>(columns, []),
              metrics: parseField(metrics, {}),
              model,
              owners: parseField(owners, {}),
              timeFilter: (row as { time_filter?: string }).time_filter ?? "",
            });
          }
        }
        if (Array.isArray(samplesData)) {
          for (let i = 0; i < samplesData.length; i++) {
            const row = samplesData[i] ?? {};
            const { table_name, sampled_on, sample_data } = row as {
              table_name: string;
              sampled_on: string;
              sample_data: string;
            };
            if (!table_name) continue;
            tableSamplesData.set(table_name, {
              table_name,
              sampled_on,
              sample_data,
            });
          }
        }

        setOverview((prev) => ({
          ...prev,
          alerts,
          tests,
          testsObject,
          failedTests,
          runAts,
          modelTestMapping,
          aggregated_models: aggregatedModels,
          graph: graphData,
          metaData,
          dbtMapping,
          testNameMapping,
          modelNodes,
          modelNodesDepends,
          macros,
          macrosOptions,
          macroModelUsedIn,
          macroDepends,
          tableSamples: tableSamplesData,
          tableSamplesDisabled:
            !Array.isArray(samplesData)
            && Boolean((samplesData as { disabled?: boolean } | null)?.disabled),
          monitoredData: monitoredDataList,
          loading: false,
          generated_at: metaData?.generated_at ?? "",
        }));
      } catch (e) {
        // eslint-disable-next-line no-console
        console.warn("[f2dq-spa] data orchestrator failed", e);
        setOverview((prev) => ({ ...prev, loading: false }));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <F2dqOverviewContext.Provider value={overview}>
      {children}
    </F2dqOverviewContext.Provider>
  );
}

function SpaContent() {
  useFetchArtefactPrefix();
  const [searchParams] = useSearchParams();
  const raw = searchParams.get("tab") ?? "";
  const tab: SpaTab = raw in TAB_TO_PAGE ? (raw as SpaTab) : DEFAULT_TAB;
  const Page = TAB_TO_PAGE[tab];
  return (
    <div className="f2dq-spa min-h-0 min-w-0 bg-background text-foreground">
      <Page />
    </div>
  );
}

export default function F2dqSpaInner() {
  return (
    <SpaErrorBoundary>
      <DashboardProviderBridge>
        <SpaContent />
      </DashboardProviderBridge>
    </SpaErrorBoundary>
  );
}
