import dayjs from 'dayjs';
import {
  Anomaly, DbtNode, DbtSource, Metric, SchemaChange,
} from '../contexts/f2dqOverviewContext';

export const F2DQ_OVERVIEW_FILE = 'overview.json';
export const DBT_MANIFEST_FILE = 'dbt_manifest.json';
export const TABLE_SAMPLE_FILE = 'table_samples.json';
export const TEST_FILE = 'tests_history.json';
export const METADATA_FILE = 'metadata.json';
export const MONITORED_FILE = 'monitored.json';
export const DATE_TIME_FORMAT = 'YYYY-MM-DDTHH:mm:ss';
export const DATE_FORMAT = 'YYYY-MM-DD';

/**
 * The set of bare filenames the f2dq SPA's ``Dashboard.tsx``
 * fetches with ``fetch('overview.json')`` and friends. The control
 * plane's SPA entry patches ``window.fetch`` (see
 * ``F2dqSpaInner.tsx``) so a fetch of one of these names is
 * rewritten to ``/api/f2dq/projects/<name>/<filename>`` before the
 * request is dispatched. Listing the filenames here keeps the
 * rewrite list close to the upstream constants.
 */
export const KNOWN_ARTEFACT_FILES: ReadonlyArray<string> = [
  F2DQ_OVERVIEW_FILE,
  DBT_MANIFEST_FILE,
  TABLE_SAMPLE_FILE,
  TEST_FILE,
  METADATA_FILE,
  MONITORED_FILE,
];

export const stripQuotes = (str: string): string => str?.replaceAll('"', '')?.replaceAll('`', '');

export const extractComponentFromIdentifier = (
  identifier: string | null, component: string,
): string => {
  if (!identifier) return '';
  const arr = identifier.split('.');
  const mapping: { [key: string]: number } = {
    database: 0,
    schema: 1,
    tableName: 2,
    columnName: 3,
    metricName: 4,
  };
  const idx = mapping[component];
  // ``idx === 0`` is the ``database`` component — a valid index. The
  // old guard was ``!idx || idx >= arr.length`` which treated 0 as
  // missing and always returned '' for ``database``.
  if (idx == null || idx < 0 || idx >= arr.length) {
    return '';
  }
  return arr[idx];
};

export const metricValue = (metric: Metric): number => {
  let value = Number(metric.value);
  if (metric.metric === 'freshness') {
    value = value / 60 / 60;
  }
  return Math.round(value * 100) / 100;
};

export const getFormatter = (metricName: string): string => {
  if (metricName === 'freshness') {
    return '{value}hrs';
  }
  if (metricName.indexOf('percent') > -1) {
    return '{value}%';
  }
  return '{value}';
};

export const generateSchemaChangeMessage = (change: SchemaChange): string => {
  let message = '';
  const detectedTime = dayjs.utc(change.detected_time).format(DATE_TIME_FORMAT);
  switch (change.operation) {
    case 'column_added':
      message = `column ${change.column_name} of type ${change.data_type} was added at ${detectedTime}`;
      break;
    case 'column_removed':
      message = `column ${change.prev_column_name} of type ${change.prev_data_type} was removed at ${detectedTime}`;
      break;
    case 'type_change':
      message = `${change.column_name} column data type was changed from ${change.prev_data_type} to 
            ${change.data_type} at ${detectedTime}`;
      break;
    default:
      message = '';
  }
  return message;
};

export const generateAnomalyIdentifier = (model: string, anomaly: Anomaly): string => {
  const { column_name: columnName } = anomaly;
  const metricName = anomaly.metric;
  return columnName
    ? `${model}.${columnName}.${metricName}`
    : `${model}..${metricName}`;
};

export const generateMetricIdentifier = (
  model: string, columnName: string, metric: Metric,
): string => {
  const metricName = stripQuotes(metric.metric);
  // use $ as placeholder for column name that doesn't exist in table metrics,
  // so we can have a uniform key structure
  return columnName
    ? `${model}.${columnName}.${metricName}`
    : `${model}..${metricName}`;
};

export const appendToMapKey = (
  map: Map<string, Array<unknown>>,
  key: string,
  item: unknown,
): Map<string, unknown> => {
  if (map.has(key)) {
    const arr = map.get(key) as Array<unknown>;
    arr.push(item);
    map.set(key, arr);
  } else {
    map.set(key, [item]);
  }
  return map;
};

export const supportedResTypes = new Set(['source', 'model', 'seed']);

/**
 * Is this dbt node flagged as monitored by the data-quality package?
 *
 * The flag lives under ``config.meta.f2dq_monitored`` — dbt renders a
 * project's ``+meta.f2dq_monitored: true`` into ``node.config.meta``,
 * with a mirror copy on ``node.meta``. A few older artefacts had it
 * flattened onto ``config`` directly, so all three locations are checked.
 *
 * Reading only ``config.f2dq_monitored`` (the pre-fix behaviour) always
 * returned false: 0 of 11 nodes passed the lineage "Monitored" filter
 * and the graph rendered empty.
 */
export const isMonitoredNode = (details?: {
  config?: unknown;
  meta?: unknown;
  source_meta?: unknown;
} | null): boolean => {
  if (!details) return false;
  const asRecord = (v: unknown): Record<string, unknown> =>
    (v && typeof v === 'object' ? v : {}) as Record<string, unknown>;
  const config = asRecord(details.config);
  const configMeta = asRecord(config.meta);
  const nodeMeta = {
    ...asRecord(details.source_meta),
    ...asRecord(details.meta),
  };
  const pick = (...vals: unknown[]): boolean =>
    vals.some((v) => v === true || v === 'true' || v === 1);
  return pick(
    configMeta.f2dq_monitored,
    nodeMeta.f2dq_monitored,
    config.f2dq_monitored,
  );
};

export const generateModelId = (details: DbtNode | DbtSource): string => {
  if (!details) {
    return '';
  }
  const {
    database, schema,
  } = details;
  let identifier = details.name;

  if (details.resource_type === 'source') {
    const sourceDetails = details as DbtSource;
    identifier = sourceDetails.identifier || details.name;
  } else {
    const modelDetails = details as DbtNode;
    identifier = modelDetails.alias || modelDetails.name;
  }
  return `${database}.${schema}.${identifier}`.toLowerCase();
};

export const copyToClipboard = (text?: string): Promise<void> => navigator.clipboard.writeText(text || '');

/**
 * Build an in-SPA link that preserves the current pathname and query.
 *
 * The f2dq SPA is mounted at ``/f2dq/<project>`` and selects its page
 * via ``?tab=``. Earlier builds linked to bare ``/macros?macro=…``
 * and ``/tables?model=…`` — absolute paths that fall outside
 * ``/f2dq/<project>``, so clicking a macro or a model in the
 * "Used In / Depends On" lists ejected the user to the control-plane
 * home page. Every cross-page link inside the SPA must go through this
 * helper (or merge into ``useSearchParams``) so the project and the
 * active tab survive navigation.
 */
export const spaLink = (
  pathname: string,
  current: URLSearchParams,
  next: Record<string, string>,
): string => {
  const params = new URLSearchParams(current);
  Object.entries(next).forEach(([k, v]) => params.set(k, v));
  const qs = params.toString();
  return qs ? `${pathname}?${qs}` : pathname;
};

/**
 * Name of the *data-quality dbt package*, whose own internal models
 * (``f2dq_metrics``, …) must be excluded from the lineage graph, the
 * model dropdown and the macro list.  ``isDqPackageNode`` below is the
 * robust check — it reads the package name off the manifest node and
 * falls back to the node's file path.
 */
export const PROJECT_NAME = 'f2dq';

/** Package names treated as "the data-quality package" itself. */
export const DQ_PACKAGE_NAMES: ReadonlySet<string> = new Set(['f2dq']);

/**
 * Derive the data-quality package name from a loaded manifest.
 *
 * A manifest contains nodes from several packages: the user's own
 * project, the dq package (``f2dq``), and adapter /
 * utility packages (``dbt``, ``dbt_bigquery``, ``dbt_utils``,
 * ``dbt_airflow_macros``).  We pick the dq package as whichever of
 * our known names actually appears in the manifest.
 *
 * Returns ``undefined`` when neither is present, in which case
 * callers fall back to the literal ``PROJECT_NAME``.
 */
export function resolveDqPackageName(graph?: {
  nodes?: Record<string, unknown>;
  sources?: Record<string, unknown>;
  macros?: Record<string, unknown>;
} | null): string | undefined {
  if (!graph) return undefined;
  const present = new Set<string>();
  const scan = (bucket?: Record<string, unknown>) => {
    if (!bucket) return;
    for (const v of Object.values(bucket)) {
      const pkg = (v as { package_name?: string } | null)?.package_name;
      if (typeof pkg === 'string') present.add(pkg);
    }
  };
  scan(graph.nodes);
  scan(graph.sources);
  scan(graph.macros);
  for (const candidate of DQ_PACKAGE_NAMES) {
    if (present.has(candidate)) return candidate;
  }
  return undefined;
}

/**
 * True when a manifest node belongs to the data-quality package (and
 * therefore must not be drawn as one of the user's models).
 *
 * Prefers an explicit package name from the manifest; falls back to
 * the node's file path (``dbt_packages/<pkg>/…``) which dbt always
 * records on every node.
 */
export function isDqPackageNode(details?: {
  package_name?: string;
  original_file_path?: string;
  root_path?: string;
} | null): boolean {
  if (!details) return false;
  const pkg = details.package_name;
  if (typeof pkg === 'string' && DQ_PACKAGE_NAMES.has(pkg)) return true;
  const path = `${details.original_file_path ?? ''}${details.root_path ?? ''}`;
  if (!path) return false;
  return /(^|[/\\])dbt_packages[\\/]f2dq[/\\]/.test(path);
}
