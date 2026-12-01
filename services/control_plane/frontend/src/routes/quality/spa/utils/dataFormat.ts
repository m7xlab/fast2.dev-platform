/**
 * Extracted from upstream ``Dashboard.tsx`` so that the
 * themed control-plane shell can re-use the same data-orchestrator
 * logic without dragging the upstream AppShell + sidebar + header
 * chrome into the themed tree.
 *
 * The three exported functions (``formatOverviewData``,
 * ``formatDbtData``, ``formatTestData``) are pure: they take a
 * parsed JSON artefact and return the projected shape the inner
 * re-themed pages (echarts metric charts, dagre lineage,
 * react-table alerts/tests/tables) consume. They are 1:1 with
 * the upstream implementations — we moved them here so we can
 * import them without importing ``Dashboard.tsx`` (which would
 * pull in the upstream's ``<F2dqOverviewContext.Provider>``
 * and its own ``<Outlet />`` that we don't want in the themed
 * tree).
 */
import dayjs from 'dayjs';
import {
  Alert,
  Anomaly,
  DbtGraph,
  DbtMacro,
  ITableSchema,
  Metric,
  F2dqModelDetails,
  SchemaChange,
  SelectOptionProps,
  TestData,
} from '../contexts/f2dqOverviewContext';
import {
  appendToMapKey,
  DQ_PACKAGE_NAMES,
  generateMetricIdentifier,
  generateModelId,
  isDqPackageNode,
  PROJECT_NAME,
  resolveDqPackageName,
  stripQuotes,
  supportedResTypes,
} from './helpers';

export interface RawOverviewData {
  type: 'alert' | 'metric' | 'schema_change' | 'schema' | 'test' | 'anomaly';
  table_name: string;
  column_name: string;
  computed_on: string;
  data: string;
}

export interface FormatOverviewDataResult {
  aggregatedModels: Map<string, F2dqModelDetails>;
  alerts: Alert[];
}

export function formatOverviewData(
  data: Array<RawOverviewData>,
  result: Map<string, F2dqModelDetails>,
): FormatOverviewDataResult {
  const alertsChanges: Alert[] = [];

  data.forEach((item: RawOverviewData) => {
    if (!item.table_name) return;
    const model = stripQuotes(item.table_name).toLowerCase();
    if (!result.has(model)) {
      const obj: F2dqModelDetails = {
        anomalies: new Map<string, Array<Anomaly>>(),
        schemaChanges: [],
        metrics: {
          tableMetrics: new Map<string, Array<Metric>>(),
          columnMetrics: new Map<string, Array<Metric>>(),
        },
        tableSchema: [],
        tests: [],
        failedTests: {},
      };
      result.set(model, obj);
    }
    const columnName = item.column_name ? item.column_name : '';
    const details = result.get(model) as F2dqModelDetails;

    if (item.type === 'alert') {
      const alert = JSON.parse(item.data) as Alert;
      alertsChanges.push(alert);
    } else if (item.type === 'metric') {
      const metric = JSON.parse(item.data) as Metric;
      metric.column_name = columnName;
      const key = generateMetricIdentifier(model, columnName, metric);
      if (columnName === '') {
        appendToMapKey(details.metrics.tableMetrics, key, metric);
      } else {
        appendToMapKey(details.metrics.columnMetrics, key, metric);
      }
    } else if (item.type === 'schema_change') {
      const schemaChange = JSON.parse(item.data) as SchemaChange;
      schemaChange.column_name = columnName;
      details.schemaChanges.push(schemaChange);
    } else if (item.type === 'schema') {
      const schema = JSON.parse(item.data) as ITableSchema;
      schema.column_name = columnName;
      details.tableSchema.push(schema);
    } else if (item.type === 'anomaly') {
      const anomaly = JSON.parse(item.data) as Anomaly;
      anomaly.column_name = columnName;
      appendToMapKey(details.anomalies, columnName, anomaly);
    }
  });

  for (const metricMap of result.values()) {
    for (const [key, metrics] of metricMap.metrics.tableMetrics) {
      const sortedMetrics = metrics.sort(
        (a: Metric, b: Metric) =>
          dayjs(a.time_window_end).diff(dayjs(b.time_window_end)),
      );
      metricMap.metrics.tableMetrics.set(key, sortedMetrics);
    }
    for (const [key, metrics] of metricMap.metrics.columnMetrics) {
      const sortedMetrics = metrics.sort(
        (a: Metric, b: Metric) =>
          dayjs(a.time_window_end).diff(dayjs(b.time_window_end)),
      );
      metricMap.metrics.columnMetrics.set(key, sortedMetrics);
    }
  }

  alertsChanges.sort((a, b) =>
    dayjs(b.time_window_end).diff(dayjs(a.time_window_end)),
  );

  return {
    aggregatedModels: result,
    alerts: alertsChanges,
  };
}

export function formatDbtData(
  graphData: DbtGraph,
  PACKAGE_NAME: string,
) {
  const dbtMapping: Record<string, string> = {};
  const testNameMapping: Record<string, string> = {};
  const modelNodes: SelectOptionProps[] = [];

  const macros: Record<string, string> = {};
  const macrosOptions: SelectOptionProps[] = [];

  const modelNodesDepends: Record<string, string[]> = {};
  const macroModelUsedIn: Record<string, string[]> = {};
  const macroDepends: Record<string, string[]> = {};

  // Keep user-project + DQ-package macros; exclude adapter/utility
  // packages (dbt, dbt_utils, dbt_bigquery, …) from the Macros dropdown.
  const dqPackage = resolveDqPackageName(graphData) ?? PROJECT_NAME;
  for (const [key, value] of Object.entries(graphData.macros)) {
    const { package_name: packageName, depends_on: dependsOn } = value as DbtMacro;
    if (
      packageName === PACKAGE_NAME
      || packageName === dqPackage
      || DQ_PACKAGE_NAMES.has(packageName ?? '')
    ) {
      dependsOn.macros.map((macro: string) => {
        if (!Object.prototype.hasOwnProperty.call(macroDepends, macro)) {
          macroDepends[macro] = [key];
        } else {
          macroDepends[macro].push(key);
        }
        return true;
      });

      macros[key] = value as unknown as string;
      macrosOptions.push({
        value: key,
        label: key,
      });
    }
  }

  Object.entries({ ...graphData.sources, ...graphData.nodes }).forEach(
    ([key, value]) => {
      const {
        resource_type: resourceType,
        test_metadata: testMetadata,
        depends_on: dependsOn,
        name,
      } = value;
      const testMetadataName = testMetadata?.name as string;
      const modelId = generateModelId(value);
      const dependsOnMacros = dependsOn?.macros || [];
      const isDqNode = isDqPackageNode(value);

      if (resourceType === 'test' && !isDqNode) {
        testNameMapping[name?.toLowerCase()] = testMetadataName || name;
      }

      if (supportedResTypes.has(resourceType) && !isDqNode) {
        dbtMapping[modelId] = key;
        // Short label from the FQN's table segment (``generateModelId``
        // already prefers alias / source identifier). Keep ``value`` as
        // the full model id so routing / lookups stay unchanged.
        const parts = modelId.split('.');
        const tableName = parts.length >= 3
          ? parts[parts.length - 1]
          : (name || modelId).toLowerCase();
        const schemaLabel = parts.length >= 3
          ? parts.slice(0, -1).join('.')
          : `${String(value.database ?? '').toLowerCase()}.${String(value.schema ?? '').toLowerCase()}`;
        modelNodes.push({
          value: modelId,
          label: tableName,
          tableName,
          schemaLabel,
        });

        modelNodesDepends[modelId] = dependsOnMacros;
      }

      for (const [k] of Object.entries(macros)) {
        if (dependsOnMacros.includes(k)) {
          if (Object.prototype.hasOwnProperty.call(macroModelUsedIn, k)) {
            macroModelUsedIn[k].push(modelId);
          } else {
            macroModelUsedIn[k] = [modelId];
          }
        }
      }
    },
  );

  return {
    dbtMapping,
    modelNodes,
    macrosOptions,
    macroModelUsedIn,
    testNameMapping,
    modelNodesDepends,
    macroDepends,
    macros,
  };
}

const DATE_TIME_FORMAT_TESTS = 'YYYY-MM-DD HH:mm:ss';

/**
 * Tests written as singular ``test my_model_x`` (dbt "data tests") get
 * no ``table_name`` from the engine — 29 of 226 rows in the demo
 * artefact. Their ``compiled_sql`` always starts with
 * ``select … from `<db>`.`<schema>`.`<table>` `` though, so the
 * owning model is recoverable. Without this, those tests were bucketed
 * under a synthetic ``' '`` key and were invisible from the model's
 * Tests tab — the "shows on the Tests page but not on the model"
 * cross-view mismatch.
 */
export function deriveTableName(test: {
  table_name?: string | null;
  compiled_sql?: string | null;
}): string | null {
  const explicit = test.table_name
    ? stripQuotes(test.table_name).trim()
    : '';
  if (explicit) return explicit.toLowerCase();
  const sql = test.compiled_sql ?? '';
  const m =
    /from\s+`?([\w-]+)`?\.`?([\w -]+)`?\.`?([\w -]+)`?/i.exec(sql) ||
    /join\s+`?([\w-]+)`?\.`?([\w -]+)`?\.`?([\w -]+)`?/i.exec(sql);
  if (!m) return null;
  return `${m[1]}.${m[2]}.${m[3]}`.toLowerCase();
}

export interface FormatTestDataResult {
  tests: TestData[];
  failedTests: Record<string, TestData[]>;
  runAts: Record<string, TestData[]>;
  testsObject: Record<string, TestData[]>;
  modelTestMapping: Record<string, TestData[]>;
}

export function formatTestData(
  tests: Array<TestData>,
): FormatTestDataResult {
  const testsObject: Record<string, TestData[]> = {};
  const failedTests: Record<string, TestData[]> = {};
  const runAts: Record<string, TestData[]> = {};
  const modelTestMapping: Record<string, TestData[]> = {};

  const testData: TestData[] = [];

  for (let index = 0; index < tests.length; index++) {
    const element = tests[index];
    const run_at = dayjs(element.run_at).format(
      DATE_TIME_FORMAT_TESTS,
    ) as string;

    // Resolve the owning model first — data tests carry no
    // ``table_name`` and would otherwise land in a synthetic bucket.
    const resolvedTable = deriveTableName(element);
    testData.push({
      ...element,
      table_name: resolvedTable ?? element.table_name ?? '',
      run_at,
    });

    const model = resolvedTable ?? ' ';

    if (
      Object.prototype.hasOwnProperty.call(
        modelTestMapping,
        element?.test_name?.toLocaleLowerCase(),
      )
    ) {
      modelTestMapping[element?.test_name?.toLocaleLowerCase()].push(element);
    } else {
      modelTestMapping[element?.test_name?.toLocaleLowerCase()] = [element];
    }

    if (
      Object.prototype.hasOwnProperty.call(testsObject, element.test_name)
    ) {
      testsObject[element.test_name].push(element);
    } else {
      testsObject[element.test_name] = [element];
    }

    // Status casing is ``Pass`` / ``Fail`` in the f2dq export — compare
    // case-insensitively like upstream (``fail`` / ``error``) so the
    // failed-test badges on the lineage graph and Tables view actually
    // light up.
    const status = (element.status || '').toLowerCase();
    if (status === 'fail' || status === 'error') {
      if (Object.prototype.hasOwnProperty.call(failedTests, model)) {
        failedTests[model].push(element);
      } else {
        failedTests[model] = [element];
      }
    }

    // QA fix — ``runAts`` is keyed by RUN TIME (upstream contract,
    // ``f2dq SPA Dashboard.tsx``), not by model. The fork
    // keyed it by model, which broke every "latest run for this model"
    // lookup downstream.
    if (Object.prototype.hasOwnProperty.call(runAts, run_at)) {
      runAts[run_at].push(element);
    } else {
      runAts[run_at] = [element];
    }
  }

  return {
    tests: testData,
    failedTests,
    runAts,
    testsObject,
    modelTestMapping,
  };
}
