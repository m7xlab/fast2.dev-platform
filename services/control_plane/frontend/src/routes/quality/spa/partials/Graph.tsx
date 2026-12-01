import React, {
  ReactElement, useCallback, useContext, useEffect, useState,
} from 'react';
import { Edge, Node } from 'reactflow';
import { useSearchParams } from 'react-router-dom';
import {
  FlowGraph, ModelDetails, Toggle, Select,
} from '../components';
import { optionsProps } from '../components/Select';
import {
  DbtNode, DbtSource, OverviewData, F2dqModelDetails, F2dqOverviewContext, SelectOptionProps,
} from '../contexts/f2dqOverviewContext';
import {
  generateEdge, generateModelId, generateNode, isMonitoredNode, supportedResTypes,
} from '../utils';

type AlertsType = 'anomaly' | 'schema_change' | 'failed_test' | null

type GraphElement = Node | Edge;

type GenerateGraphProps = {
    overview: OverviewData;
  modelName?: string | null;
  modelType?: string | null;
  monitored?: boolean;
  alerts?: AlertsType;
}

type GenerateGraphResponseProps = {
  elements: Array<GraphElement>;
  nodes: Array<optionsProps>;
}

const getAlertData = (modelId: string, aggregatedModels: Map<string, F2dqModelDetails>) => {
  if (aggregatedModels.has(modelId)) {
    const {
      anomalies,
      schemaChanges,
    } = aggregatedModels.get(modelId) as F2dqModelDetails;

    return { anomalies, schemaChanges };
  }
  return { anomalies: new Map(), schemaChanges: [] };
};

const generateGraph = (
  {
    overview, modelName,
    modelType, monitored,
    alerts,
  }: GenerateGraphProps,
): GenerateGraphResponseProps => {
  const elements: Array<GraphElement> = [];
  const nodeSet = new Set();
  const elementObj: Record<string, string> = {};
  const edgesArr: Record<string, string>[] = [];

  const nodes: optionsProps[] = [];

  const {
    graph,
    dbtMapping,
    modelNodes,
    aggregated_models: aggregatedModels,
    failedTests,
  } = overview;

  if (!graph || !modelNodes) {
    return { elements, nodes };
  }

  const { nodes: dbtNodes, sources: dbtSources } = graph;
  const allNodes = { ...dbtNodes, ...dbtSources };

  const failedKeys = failedTests ? Object.keys(failedTests) : [];
  const failedTestKeys = new Set([...failedKeys]);

  if (modelName) {
    const {
      parent_map: parentNodes,
      child_map: childNodes,
    } = graph;
    // FQNs are lowercased in ``generateModelId`` / model select values;
    // accept either casing from the URL.
    const modelTitle = dbtMapping[modelName]
      ?? dbtMapping[modelName.toLowerCase()];

    // get all the parents and the child nodes of the model name;
    const modelParentNodes = (modelTitle && parentNodes[modelTitle]) || [];
    const modelChildNodes = (modelTitle && childNodes[modelTitle]) || [];

    const details = modelTitle ? allNodes[modelTitle] : undefined;
    if (!details) {
      return { elements, nodes };
    }
    const modelId = generateModelId(details);
    if (!modelId) {
      return { elements, nodes };
    }

    const { anomalies, schemaChanges } = getAlertData(modelId, aggregatedModels);

    if (!nodeSet.has(modelId)) {
      nodeSet.add(modelId);
      const n = generateNode({
        index: '0',
        modelId,
        details,
        failedTests: failedTestKeys?.has(modelId),
        anomalies: anomalies?.size > 0,
        schemaChanges: schemaChanges?.length > 0,
      });
      elements.push(n);
      elementObj[modelId] = '0';

      const parentNodesLength = modelParentNodes.length;
      const parentSet = new Set();
      const childSet = new Set();

      for (let index = 0; index < parentNodesLength; index++) {
        const parent = modelParentNodes?.[index];
        const parentDetails = allNodes?.[parent];
        if (!parentDetails) continue;
        const { resource_type: resourceType } = parentDetails;

        if (supportedResTypes?.has(resourceType)) {
          const parentModelId = generateModelId(parentDetails);
          if (!parentSet.has(parentModelId)) {
            parentSet.add(parentModelId);
            const {
              anomalies: parentAnomalies,
              schemaChanges: parentSchemaChanges,
            } = getAlertData(parentModelId, aggregatedModels);

            const key = index + 1;
            const parentNode = generateNode({
              modelId: parentModelId,
              index: key,
              details: parentDetails,
              failedTests: failedTestKeys?.has(parentModelId),
              anomalies: parentAnomalies?.size > 0,
              schemaChanges: parentSchemaChanges?.length > 0,
            });
            elements.push(parentNode);
            elementObj[parentModelId] = key?.toString();

            edgesArr.push({
              from: parentModelId,
              to: modelId,
            });
          }
        }
      }

      for (let index = 0; index < modelChildNodes.length; index++) {
        const child = modelChildNodes?.[index];

        const childDetails = allNodes?.[child];
        if (!childDetails) continue;
        const { resource_type: resourceType } = childDetails;
        if (supportedResTypes?.has(resourceType)) {
          const childModelId = generateModelId(childDetails);
          if (!childSet.has(childModelId)) {
            childSet.add(childModelId);
            const {
              anomalies: childAnomalies,
              schemaChanges: childSchemaChanges,
            } = getAlertData(childModelId, aggregatedModels);

            const key = index + 1 + parentNodesLength;
            const childNode = generateNode({
              modelId: childModelId,
              index: key,
              details: childDetails,
              anomalies: childAnomalies?.size > 0,
              failedTests: failedTestKeys?.has(childModelId),
              schemaChanges: childSchemaChanges?.length > 0,
            });
            elements.push(childNode);
            elementObj[childModelId] = key?.toString();

            edgesArr.push({
              from: modelId,
              to: childModelId,
            });
          }
        }
      }
    }
  } else {
    for (let index = 0; index < modelNodes.length; index++) {
      const currentNode = modelNodes?.[index];
      // ``value`` is the model FQN (routing id). ``label`` may be the
      // short table name for hierarchical selects.
      const modelTitle = dbtMapping?.[currentNode.value]
        ?? dbtMapping?.[currentNode.value?.toLowerCase?.()];
      const details = modelTitle ? allNodes?.[modelTitle] : undefined;
      if (!details) continue;
      const modelId = generateModelId(details);
      if (!modelId) continue;

      // for monitored nodes
      // The dbt model config key is ``f2dq_monitored``.
      // Checking any other key meant that with the "Monitored" filter on (the
      // default) EVERY node was filtered out and the lineage graph
      // rendered empty.
      // The flag lives under ``config.meta`` (dbt renders a
      // project's ``+meta.f2dq_monitored`` there), not on ``config``
      // itself. Reading ``config.f2dq_monitored`` still returned
      // false for every node, so the graph stayed empty and the
      // user saw one stranded node. ``isMonitoredNode`` checks
      // ``config.meta`` / ``meta`` / ``config`` and both spellings.
      const isNodeMonitored = isMonitoredNode(details);
      const { anomalies, schemaChanges } = getAlertData(modelId, aggregatedModels);

      if (alerts === 'anomaly' && anomalies?.size < 1) {
        continue;
      } else if (alerts === 'schema_change' && schemaChanges?.length < 1) {
        continue;
      } else if (alerts === 'failed_test' && !failedTestKeys?.has(modelId)) {
        continue;
      }
      if (monitored && !isNodeMonitored) {
        continue;
      }
      // check if model type exists and this currentNode is of that type
      if (modelType && modelType !== details?.resource_type) {
        continue;
      }

      const node = generateNode({
        index,
        modelId,
        details,
        failedTests: failedTestKeys?.has(modelId),
        anomalies: anomalies?.size > 0,
        schemaChanges: schemaChanges?.length > 0,
      });
      elementObj[modelId] = index?.toString();

      nodes.push({
        label: modelId,
        value: modelId,
      });
      elements.push(node);

      if (details.resource_type !== 'source') {
        const d = details as DbtNode;
        const parentNodes = new Set(d?.depends_on?.nodes);
        parentNodes?.forEach((parent) => {
          const parentNode: DbtNode | DbtSource = dbtNodes?.[parent]
            ? dbtNodes?.[parent]
            : dbtSources?.[parent];
          if (parentNode) {
            const parentModelId = generateModelId(parentNode);
            edgesArr.push({
              from: parentModelId,
              to: modelId,
            });
          }
        });
      }
    }
  }

  for (let index = 0; index < edgesArr?.length; index++) {
    const { from, to } = edgesArr?.[index];
    const edge = generateEdge({ obj: elementObj, from, to });
    if (edge?.source && edge?.target) {
      elements.push(edge);
    }
  }

  return { elements, nodes };
};

export interface GraphPartialProps {
  modelName?: string | null;
  showModelDetails?: boolean;
  showFilter?: boolean;
}

export enum ModelTabs {
  ANOMALIES = 'anomaly',
  SCHEMA_CHANGES = 'schema',
  METRICS = 'metrics',
  TESTS = 'tests',
}

function GraphPartial(params: GraphPartialProps): ReactElement {
  const {
    modelName = null,
    showModelDetails = true,
    showFilter = true,
  } = params;
  const [monitored, setMonitored] = useState(true);
  const [, setURLSearchParams] = useSearchParams();
  const [searchParams] = useSearchParams();

  const overview: OverviewData = useContext(F2dqOverviewContext);

  const { graph } = overview;

  const overviewDataLoaded = !!graph;
  const [modelType, setModelType] = useState<string | null>(null);
  const [alerts, setAlerts] = useState<AlertsType>(null);
  const [activeTab, setActiveTab] = useState(ModelTabs.ANOMALIES);

  // This reads the outer ``?tab`` param that the left rail
  // uses to choose the PAGE.  The model-detail tab strip (anomalies /
  // schema changes / metrics / tests) must not write to it, or
  // switching tabs throws the whole page back to Alerts.  It owns
  // ``?section`` instead — same fix as ``pages/Tables.tsx``.
  const section = searchParams.get('section') as unknown;
  const model = searchParams.get('model') as string;

  useEffect(() => {
    if (section === 'test' || section === 'tests') {
      setActiveTab(ModelTabs.TESTS);
    } else {
      setActiveTab(section ? section as ModelTabs : ModelTabs.ANOMALIES);
    }

    return () => {
      setActiveTab(ModelTabs.ANOMALIES);
    };
  }, []);

  const { elements, nodes } = generateGraph({
    overview,
    modelName,
    modelType,
    monitored,
    alerts,
  });

  const toggleModelType = (type: string) => {
    setModelType((prevType: string | null) => {
      if (prevType === type) {
        return null;
      }
      return type;
    });
    setAlerts(null);
  };

  const toggleAlerts = (name: AlertsType) => {
    setAlerts((prevName: AlertsType) => {
      if (prevName === name) {
        return null;
      }
      return name;
    });
    setModelType(null);
  };

  const toggleMonitored = useCallback(() => {
    setMonitored(!monitored);
  }, [monitored]);

  // Merge, don't replace: the outer ``?tab`` param selects the
  // PAGE and must survive an inner tab switch.  We only set
  // ``section`` (and ``model`` when we have one).
  const setInnerParams = (next: Record<string, string>) => {
    setURLSearchParams((prev) => {
      const merged = new URLSearchParams(prev);
      Object.entries(next).forEach(([k, v]) => merged.set(k, v));
      return merged;
    });
  };

  const toggleTabs = (tabName: ModelTabs) => {
    setActiveTab(tabName);
    if (model) {
      setInnerParams({ model, section: tabName });
    } else {
      setInnerParams({ section: tabName });
    }
  };

  const handleChange = (option: SelectOptionProps | null) => {
    if (option) {
      if (activeTab) {
        setInnerParams({ model: option.value, section: activeTab });
      } else {
        setInnerParams({ model: option.value });
      }
    }
  };

  return (
    <>
      {showFilter && (
        <div className="mb-3 w-full max-w-md">
          <Select
            value={model ? { label: model.split('.').pop() || model, value: model } : null}
            options={nodes}
            handleChange={handleChange}
            placeholder="Find a model to highlight…"
          />
        </div>
      )}

      <div className="mb-2 flex flex-wrap items-center justify-between gap-x-6 gap-y-2 px-1">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Source Nodes"
            onClick={() => toggleModelType('source')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${modelType === 'source' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-source rounded-tooltip" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Source</p>
          </button>
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Seed Nodes"
            onClick={() => toggleModelType('seed')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${modelType === 'seed' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-seed rounded-tooltip" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Seed</p>
          </button>
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Model Nodes"
            onClick={() => toggleModelType('model')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${modelType === 'model' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-model rounded-tooltip" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Model</p>
          </button>
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Failed Test"
            onClick={() => toggleAlerts('failed_test')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${alerts === 'failed_test' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-graph-failed-test rounded-full" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Failed Test</p>
          </button>
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Anomaly Nodes"
            onClick={() => toggleAlerts('anomaly')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${alerts === 'anomaly' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-graph-anomaly rounded-full" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Anomaly</p>
          </button>
          <button
            type="button"
            disabled={!showModelDetails}
            title="Toggle Schema Change Nodes"
            onClick={() => toggleAlerts('schema_change')}
            className={`flex items-center whitespace-nowrap rounded px-1 ${alerts === 'schema_change' && 'active-tab'}`}
          >
            <div className="w-3 h-3 bg-graph-schema-change rounded-full" />
            <p className="ml-1.5 text-xs font-medium text-muted-foreground">Schema Change</p>
          </button>
        </div>
        {showModelDetails && (
          <div>
            <Toggle
              label1="Monitored"
              label2="All Nodes"
              onChange={toggleMonitored}
            />
          </div>
        )}
      </div>
      <div
        className="grid h-full grid-cols-1 gap-4 overflow-hidden rounded-lg border border-border bg-card xl:grid-cols-12"
      >
        <div className={`min-w-0 ${showModelDetails ? 'xl:col-span-8' : 'xl:col-span-12'}`}>
          {overviewDataLoaded && (
            <FlowGraph
              data={elements}
              disableClick={!showModelDetails}
              modelName={modelName}
            />
          )}
        </div>

        {showModelDetails && <ModelDetails activeTab={activeTab} toggleTabs={toggleTabs} />}
      </div>
    </>
  );
}

export default GraphPartial;
