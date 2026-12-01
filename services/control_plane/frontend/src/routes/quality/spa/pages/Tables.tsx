import React, {
  ReactElement,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import { FaRegSmileWink } from 'react-icons/fa';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import {
  DynamicTable,
  EmptyContent,
  MetricCharts,
  SchemaChanges,
  Select,
  TableSchema,
} from '../components';
import {
  OverviewData,
  F2dqModelDetails,
  F2dqOverviewContext,
  SelectOptionProps,
} from '../contexts/f2dqOverviewContext';
import useModel from '../hooks/useModel';
import { GraphPartial, MetaData } from '../partials';
import { TestsPanel } from '@/routes/quality/TestsPanel';
import { BookOpen, ChevronRight, Search } from 'lucide-react';
import { useF2dqProject } from '../F2dqProjectContext';
import { spaLink } from '../utils';
import colors from '../utils/colors.js';

const showA = true;

/**
 * Inner section nav for a model's detail page.
 *
 * Data-driven so nav / active-state / target never drift.
 * Panel mode: only the active ``?section`` is rendered
 * (sticky-nav acts as real tabs, not scroll-spy markers). Same URL
 * contract (``?section=``), no stacked 7-section scroll desert.
 */
const SECTIONS = [
  { id: 'anomalies', label: 'Anomalies' },
  { id: 'metrics', label: 'Metrics' },
  { id: 'schema', label: 'Schemas' },
  { id: 'graph', label: 'Lineage' },
  { id: 'tests', label: 'Tests' },
  { id: 'codes', label: 'Code' },
  { id: 'sample', label: 'Sample' },
] as const;

type SectionId = (typeof SECTIONS)[number]['id'];

const isSectionId = (value: string | null): value is SectionId => (
  !!value && SECTIONS.some((s) => s.id === value)
);

const Tables: React.FC = (): ReactElement => {
  const overview: OverviewData = useContext(F2dqOverviewContext);
  const {
    loading, modelNodes, dbtMapping, graph, modelNodesDepends, tableSamples,
    tableSamplesDisabled,
  } = overview;
  const [callApi, setCallApi] = useState(true);
  const [optionValue, setOptionValue] = useState<SelectOptionProps | null>();
  const [, setURLSearchParams] = useSearchParams();

  const [searchParams] = useSearchParams();
  const { pathname } = useLocation();
  const { name: projectName } = useF2dqProject();
  const [indexQuery, setIndexQuery] = useState('');
  const model = searchParams.get('model') as string;

  // Section nav owns ``?section`` and never touches ``?tab``.
  const sectionParam = searchParams.get('section');
  const activeSection: SectionId = isSectionId(sectionParam)
    ? sectionParam
    : 'anomalies';

  const [modelDetails, setModelDetails] = useState<F2dqModelDetails>();

  // Group by ``database.schema`` so the dropdown reads as hierarchy
  // instead of a wall of wrapping FQNs.
  const groupedModelOptions = useMemo(() => {
    const groups = new Map<string, SelectOptionProps[]>();
    for (const node of modelNodes) {
      const key = node.schemaLabel || 'Other';
      const list = groups.get(key);
      if (list) {
        list.push(node);
      } else {
        groups.set(key, [node]);
      }
    }
    return Array.from(groups.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([label, options]) => ({
        label,
        options: [...options].sort((a, b) => (
          (a.tableName || a.label).localeCompare(b.tableName || b.label)
        )),
      }));
  }, [modelNodes]);

  const [rawSql, compiledSql] = useMemo(() => {
    const res = graph?.nodes?.[dbtMapping?.[model]];
    // dbt >= 1.3 emits raw_code/compiled_code; older manifests used
    // raw_sql/compiled_sql. Read the new names first, fall back to the old.
    const result = res?.raw_code ?? res?.raw_sql ?? '';
    const result2 = res?.compiled_code ?? res?.compiled_sql ?? '';

    return [result, result2];
  }, [graph, dbtMapping, model]);

  const { init } = useModel();

  const handleChange = (option: SelectOptionProps | null) => {
    if (option) {
      setOptionValue(option);
      const details = init(overview, option?.value) as F2dqModelDetails;
      setModelDetails(details);
      // Preserve whichever section the user is on, but never clobber
      // the outer ``tab`` param. Keep model FQN as the select value.
      setURLSearchParams((prev) => {
        const next = new URLSearchParams(prev);
        next.set('model', option.value);
        if (!isSectionId(next.get('section'))) {
          next.set('section', 'anomalies');
        }
        return next;
      });
    }
  };

  const selectSection = (idName: SectionId) => {
    setURLSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set('section', idName);
      return next;
    });
  };

  useEffect(() => {
    if (model && !loading && callApi) {
      setCallApi(false);
      const details = init(overview, model) as F2dqModelDetails;
      const matched = modelNodes.find((n) => n.value === model);
      setOptionValue(matched ?? {
        value: model,
        label: model.split('.').pop() || model,
        tableName: model.split('.').pop() || model,
        schemaLabel: model.includes('.')
          ? model.split('.').slice(0, -1).join('.')
          : undefined,
      });
      setModelDetails(details);
    }
  }, [loading, modelNodes]);

  // Normalize missing/invalid ``?section`` once a model is loaded so
  // deep links and sticky-nav stay aligned (panel mode).
  useEffect(() => {
    if (!modelDetails) return;
    if (isSectionId(sectionParam)) return;
    setURLSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set('section', 'anomalies');
      return next;
    });
  }, [modelDetails, sectionParam, setURLSearchParams]);

  const renderActiveSection = () => {
    switch (activeSection) {
      case 'anomalies':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="outlet">
              <MetricCharts
                modelDetails={modelDetails!}
                showAnomalies={showA}
                showTitle={false}
                fullWidth={false}
              />
            </div>
          </div>
        );
      case 'metrics':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="outlet">
              <MetricCharts
                modelDetails={modelDetails!}
                showAnomalies={false}
                showTitle={false}
                fullWidth={false}
              />
            </div>
          </div>
        );
      case 'schema':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4 xl:grid-cols-2">
              <TableSchema
                tableSchemas={modelDetails!.tableSchema}
                showTitle={false}
              />
              <SchemaChanges modelDetails={modelDetails!} showTitle={false} />
            </div>
          </div>
        );
      case 'graph':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="relative graph-view">
              <GraphPartial
                modelName={model}
                showModelDetails={false}
                showFilter={false}
              />
            </div>
          </div>
        );
      case 'tests':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
              <TestsPanel modelName={model} embedded />
            </div>
          </div>
        );
      case 'codes':
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <MetaData
              tabs={[
                {
                  label: 'SQL',
                  data: rawSql ? rawSql.trim() : null,
                  language: 'sql',
                },
                {
                  label: 'Compiled SQL',
                  data: compiledSql ? compiledSql.toString().trim() : null,
                  language: 'sql',
                },
              ]}
            />

            <div>
              <h3 className="mt-4 mb-2 text-md font-medium">Macros</h3>
              <ul className="marker:text-primary space-y-3 text-muted-foreground">
                {modelNodesDepends?.[model]?.map((macro) => (
                  <li
                    className="text-sm mb-1 font-semibold text-primary"
                    key={macro}
                  >
                    <Link
                      to={spaLink(pathname, searchParams, {
                        tab: 'macros',
                        macro,
                      })}
                    >
                      {macro}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        );
      case 'sample':
        if (tableSamplesDisabled) {
          return (
            <div className="rounded-md bg-card px-3 py-10 text-center text-sm text-muted-foreground">
              Disabled by Administrator
            </div>
          );
        }
        return (
          <div className="bg-card rounded-md px-3 py-4">
            <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
              <DynamicTable
                values={
                  (((tableSamples.get(model)?.sample_data as string)
                    ? JSON.parse(
                        tableSamples.get(model)?.sample_data as string,
                    )
                    : null) || null) as unknown as Record<string, string>[]
                }
              />
            </div>
          </div>
        );
      default:
        return null;
    }
  };

  const catalogNode = model ? dbtMapping?.[model] : undefined;
  const indexRows = useMemo(() => {
    const q = indexQuery.trim().toLowerCase();
    return modelNodes
      .map((n) => {
        const details = overview.aggregated_models.get(n.value);
        let anomalies = 0;
        details?.anomalies.forEach((list) => { anomalies += list.length; });
        const metrics = (details?.metrics.tableMetrics.size ?? 0) + (details?.metrics.columnMetrics.size ?? 0);
        return {
          node: n, anomalies, metrics, schemaChanges: details?.schemaChanges.length ?? 0,
        };
      })
      .filter((r) => !q || r.node.value.toLowerCase().includes(q))
      .sort((a, b) => (b.metrics > 0 ? 1 : 0) - (a.metrics > 0 ? 1 : 0)
        || b.anomalies - a.anomalies
        || (a.node.tableName || a.node.label).localeCompare(b.node.tableName || b.node.label));
  }, [modelNodes, overview.aggregated_models, indexQuery]);

  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight">Tables</h1>
          <p className="text-sm text-muted-foreground">Metrics, anomalies, schema, lineage, tests and samples per model.</p>
        </div>
        {catalogNode && projectName && (
          <Link
            to={`/f2dc/${encodeURIComponent(projectName)}#/node/${catalogNode}`}
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border px-3 text-xs font-medium hover:bg-muted"
            title="Open this model in the Data Catalog"
          >
            <BookOpen className="h-3.5 w-3.5" />
            Open in Data Catalog
          </Link>
        )}
      </div>
      <div className="w-full md:max-w-2xl">
        <Select
          value={optionValue}
          options={groupedModelOptions}
          handleChange={handleChange}
          placeholder="Search tables…"
        />
      </div>

      {modelDetails ? (
        <div className="flex min-w-0 flex-col w-full tables-detail">
          <nav className="sticky-nav" aria-label="Table sections">
            <ul className="flex flex-wrap items-center gap-x-4 gap-y-1">
              {SECTIONS.map(({ id, label }) => (
                <li key={id} className={activeSection === id ? 'active-tab' : ''}>
                  <button
                    type="button"
                    onClick={() => selectSection(id)}
                    data-dev-hint={`f2dq-table-section-${id}`}
                    aria-current={activeSection === id ? 'page' : undefined}
                  >
                    {label}
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          <section
            id={activeSection}
            className="section-panel"
            data-section={activeSection}
          >
            {renderActiveSection()}
          </section>
        </div>
      ) : (
        <div className="overflow-hidden rounded-lg border border-border bg-card">
          <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
            <span className="text-sm font-medium">
              {indexRows.length}
              {' '}
              models
            </span>
            <div className="relative w-56">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="search"
                value={indexQuery}
                onChange={(e) => setIndexQuery(e.target.value)}
                placeholder="Filter models…"
                aria-label="Filter models"
                className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
            </div>
          </div>
          {loading ? (
            <p className="px-4 py-6 text-sm text-muted-foreground">Loading models…</p>
          ) : indexRows.length === 0 ? (
            <EmptyContent text="No models found">
              <FaRegSmileWink size={40} color={colors.primary} />
            </EmptyContent>
          ) : (
            <ul className="divide-y divide-border">
              {indexRows.map(({
                node, anomalies, metrics, schemaChanges,
              }) => (
                <li key={node.value}>
                  <button
                    type="button"
                    onClick={() => handleChange(node)}
                    className="flex w-full items-center gap-3 px-4 py-2.5 text-left text-sm hover:bg-muted/40"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium">{node.tableName || node.label}</span>
                      <span className="block truncate font-mono text-[11px] text-muted-foreground">{node.schemaLabel}</span>
                    </span>
                    {metrics > 0 ? (
                      <span className="shrink-0 text-xs text-muted-foreground">
                        {metrics}
                        {' '}
                        metrics
                      </span>
                    ) : (
                      <span className="shrink-0 text-xs text-muted-foreground/70">not monitored</span>
                    )}
                    {anomalies > 0 && (
                      <span className="shrink-0 rounded-full border border-warning/30 bg-warning/15 px-2 py-0.5 text-xs font-medium text-warning">
                        {anomalies}
                        {' '}
                        anomalies
                      </span>
                    )}
                    {schemaChanges > 0 && (
                      <span className="shrink-0 rounded-full border border-info/30 bg-info/15 px-2 py-0.5 text-xs font-medium text-info">
                        {schemaChanges}
                        {' '}
                        schema
                      </span>
                    )}
                    <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
};

export default Tables;
