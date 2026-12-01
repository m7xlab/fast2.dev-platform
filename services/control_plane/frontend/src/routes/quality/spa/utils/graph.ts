/**
 * Dagre layout helper for the F2DQ lineage graph.
 *
 * Forked from ``f2dq SPA utils/graph.ts``. The upstream uses
 * ``react-flow-renderer@9.x`` which exposes ``Elements``, ``Node``,
 * ``Edge``, ``ArrowHeadType``, ``isNode`` etc. The modern fork
 * ``reactflow@11.x`` removed ``Elements`` (it is now just
 * ``Node[] | Edge[]``), dropped ``ArrowHeadType`` (use
 * ``MarkerType.ArrowClosed``), and moved ``isNode`` into
 * ``@reactflow/core`` (re-exported as ``isNode`` from ``reactflow``).
 *
 * The maths is unchanged: dagre positions every node, we shift by
 * half the default node size, and we keep the upstream's jitter
 * (``Math.random() / 1000``) so nodes that share a column don't
 * z-fight.
 */
import dagre from 'dagre';
import {
  Edge,
  isNode,
  MarkerType,
  Node,
  Position,
} from 'reactflow';
import type { DbtNode, DbtSource } from '../contexts/f2dqOverviewContext';

const DEFAULT_WIDTH = 200;
const DEFAULT_HEIGHT = 44;

type FlowElement = Node | Edge;

type getLayoutElementsRet = {
  res: FlowElement[];
  elementMapping: Record<string, number>;
};

/**
 * Lay out the graph with dagre.
 *
 * ``direction`` is ``'LR'`` (left-to-right) by default — the
 * upstream dbt lineage convention. ``'TB'`` (top-to-bottom) is the
 * fallback used by the settings page.
 */
const getLayoutElements = (
  elements: FlowElement[],
  direction: 'LR' | 'TB' = 'LR',
): getLayoutElementsRet => {
  const dagreGraph = new dagre.graphlib.Graph();
  dagreGraph.setDefaultEdgeLabel(() => ({}));
  dagreGraph.setGraph({ rankdir: direction, nodesep: 28, ranksep: 72 });

  const isHorizontal = direction === 'LR';

  for (const element of elements) {
    if (isNode(element)) {
      dagreGraph.setNode(element.id, {
        width: DEFAULT_WIDTH,
        height: DEFAULT_HEIGHT,
      });
    } else {
      dagreGraph.setEdge(element.source, element.target);
    }
  }

  dagre.layout(dagreGraph);

  const newElements: FlowElement[] = [];
  const elementsObj: Record<string, number> = {};

  for (let index = 0; index < elements.length; index++) {
    const element = elements[index];

    if (isNode(element)) {
      elementsObj[element.data?.id as string] = index;

      const nodeWithPosition = dagreGraph.node(element.id);
      // React Flow v11 mutates the node's targetPosition / sourcePosition
      // in place (no spread needed).
      element.targetPosition = isHorizontal ? Position.Left : Position.Top;
      element.sourcePosition = isHorizontal ? Position.Right : Position.Bottom;

      element.position = {
        x: nodeWithPosition.x - DEFAULT_WIDTH / 2 + Math.random() / 1000,
        y: nodeWithPosition.y - DEFAULT_HEIGHT / 2,
      };
    }

    newElements.push(element);
  }

  return {
    res: newElements,
    elementMapping: elementsObj,
  };
};

/**
 * Resource type → accent colour. Uses control-plane graph tokens
 * (``--graph-source`` / ``--graph-seed`` / ``--graph-model``) defined
 * per ``[data-theme]`` in ``globals.css``. CSS variables work in
 * inline ``border`` / ``background`` styles.
 */
const resourceTypeColors: Record<string, string> = {
  source: 'var(--graph-source)',
  model: 'var(--graph-model)',
  seed: 'var(--graph-seed)',
};

type GenerateNodeProps = {
  index: number | string;
  modelId: string;
  details: DbtNode | DbtSource;
  anomalies: boolean;
  schemaChanges: boolean;
  failedTests: boolean;
};

/**
 * Build a React Flow ``Node`` for a dbt model.
 *
 * The upstream used ``key`` on the node (an anti-pattern in
 * reactflow v11 where node identity is the ``id``). The forked
 * version drops ``key``; React Flow keys by ``id``.
 */
const generateNode = ({
  modelId,
  index,
  details,
  anomalies,
  schemaChanges,
  failedTests,
}: GenerateNodeProps): Node => ({
  id: index?.toString(),
  type: 'custom-node',
  data: {
    id: modelId,
    label: details.name,
    otherName: modelId.replace(`.${details.name}`, ''),
    anomalies,
    schemaChanges,
    failedTests,
    borderColor: resourceTypeColors[details.resource_type],
  },
  position: { x: 0, y: 0 },
  style: {
    background: resourceTypeColors[details.resource_type],
  },
});

type GenerateEdgeProps = {
  obj: Record<string, string>;
  from: string;
  to: string;
};

const generateEdge = ({ obj, from, to }: GenerateEdgeProps): Edge => {
  const source = obj?.[from];
  const target = obj?.[to];

  const id = `e${source}-${target}`;
  return {
    id,
    source,
    target,
    markerEnd: {
      type: MarkerType.ArrowClosed,
    },
  };
};

export { generateEdge, generateNode, getLayoutElements };
