/**
 * Lineage graph renderer — fork of ``f2dq SPA components/FlowGraph.tsx``.
 *
 * The upstream used the legacy ``react-flow-renderer@9.x`` API which
 * carried both nodes and edges inside a single ``Elements`` array and
 * accepted ``onElementClick`` / ``onElementsRemove`` / ``onLoad``. The
 * modern ``reactflow@11.x`` API splits them into ``nodes`` and
 * ``edges`` props, exposes ``onNodeClick`` / ``onEdgesDelete`` /
 * ``onInit`` instead, and prefers ``useReactFlow`` for imperative
 * actions (fitView, setCenter).
 *
 * The behaviour is preserved: dagre lays out the graph, click a node
 * to highlight its lineage path, drag to reposition, pan/zoom via
 * the controls. See ``utils/graph.ts`` for the layout helper.
 */
import React, {
  MouseEvent as ReactMouseEvent,
  ReactElement,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import ReactFlow, {
  ConnectionLineType,
  Controls,
  Edge,
  EdgeChange,
  Node,
  NodeChange,
  ReactFlowInstance,
  ReactFlowProvider,
  getIncomers,
  getOutgoers,
  isEdge,
  isNode,
  useEdgesState,
  useNodesState,
} from 'reactflow';
import { useLocation, useSearchParams } from 'react-router-dom';
import '../graph.css';
import { ModelTabs } from '../partials/Graph';
import { getLayoutElements } from '../utils';
import CustomNode from './CustomNode';

const FIT_VIEW_OPTIONS = { padding: 0.15, maxZoom: 1 };

export interface FlowGraphProps {
  data: Array<Node | Edge>;
  disableClick?: boolean;
  modelName?: string | null;
}

const nodeTypes = {
  'custom-node': CustomNode,
};

const findNodeInElement = (
  modelName: string | null,
  elements: Array<Node | Edge>,
): Node | null => {
  if (modelName) {
    const node = elements.find(
      (element) => isNode(element) && element.data?.id === modelName,
    );
    return (node as Node) ?? null;
  }
  return null;
};

function FlowGraph(params: FlowGraphProps): ReactElement {
  const { data, disableClick = false, modelName = null } = params;
  const instanceRef = useRef<ReactFlowInstance | null>(null);
  // The graph container, observed so ``fitView`` re-runs when
  // the canvas is resized (late CSS, sidebar collapse, window resize).
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [, setURLSearchParams] = useSearchParams();
  const { pathname } = useLocation();

  const { res, elementMapping } = useMemo(
    () => getLayoutElements(data),
    [data],
  );

  // ``useNodesState``/``useEdgesState`` return ``[state, setState,
  // onChange]`` where the third element is the change handler for
  // ``onNodesChange``/``onEdgesChange``.
  const [nodes, setNodes, onNodesChange] = useNodesState(res.filter(isNode));
  const [edges, setEdges, onEdgesChange] = useEdgesState(res.filter(isEdge));

  const [searchParams] = useSearchParams();

  const [loading, setLoading] = useState<boolean>(false);

  const model = searchParams.get('model') as string;
  // ``pageTab`` is the OUTER left-rail page selector
  // (``lineage`` / ``tables`` …).  It is only read to know whether we
  // are on a graph-bearing page; the inner model-detail tab strip
  // lives on ``?section``.  Renaming it makes the distinction
  // obvious at each use site.
  const pageTab = searchParams.get('tab') as string;
  const section = searchParams.get('section') as string;

  useEffect(() => {
    setNodes(res.filter(isNode));
    setEdges(res.filter(isEdge));
  }, [data, res, setNodes, setEdges]);

  const resetHighlight = (): void => {
    setNodes((current) =>
      current.map((node) => ({
        ...node,
        style: { ...node.style, opacity: 1 },
        data: { ...node.data, active: false },
      })),
    );
    setEdges((current) =>
      current.map((edge) => ({ ...edge, animated: false })),
    );
  };

  const highlightPath = (node: Node, check: boolean): void => {
    // ``getIncomers``/``getOutgoers`` in ``reactflow@11`` take
    // ``(node, nodes, edges)`` — the third argument is the edge
    // list, which the upstream used the merged array for.
    const allNodes = check ? res.filter(isNode) : nodes;
    const allEdges = check ? res.filter(isEdge) : edges;
    const incomerIds = new Set(
      getIncomers(node, allNodes, allEdges).map((i) => i.id),
    );
    const outgoerIds = new Set(
      getOutgoers(node, allNodes, allEdges).map((o) => o.id),
    );

    setNodes((current) =>
      current.map((n) => {
        const highlight =
          n.id === node.id ||
          incomerIds.has(n.id) ||
          outgoerIds.has(n.id);
        return {
          ...n,
          style: { ...n.style, opacity: highlight ? 1 : 0.25 },
          data: { ...n.data, active: n.id === node.id },
        };
      }),
    );
    setEdges((current) =>
      current.map((edge) => {
        const connectedToHighlighted =
          edge.source === node.id || edge.target === node.id;
        const animated =
          incomerIds.has(edge.source) &&
          (incomerIds.has(edge.target) || node.id === edge.target);
        return {
          ...edge,
          animated: connectedToHighlighted || animated,
          style: {
            ...edge.style,
            opacity:
              connectedToHighlighted ||
              incomerIds.has(edge.source) ||
              outgoerIds.has(edge.target) ||
              edge.source === node.id ||
              edge.target === node.id
                ? 1
                : 0.25,
          },
        };
      }),
    );
  };

  // ``fitView`` was called from a ``setTimeout(…, 1)``.
  //
  // In our themed shell the graph container is styled by CSS
  // (``.layoutFlow { height: calc(100vh - 14rem) }``) that only takes
  // effect after layout, and the sidebar/grid settle a frame later.
  // React Flow therefore measured a stale — often far too small —
  // container, computed a zoom that "fit" everything into 162px, and
  // then the real canvas grew around that stale transform: nodes sat
  // below the fold and were unclickable.
  //
  // We now fit on the next animation frame *and* re-fit whenever the
  // container is resized, which covers the late CSS, the sidebar
  // collapse and window resize.
  const fitElements = (): void => {
    // Two frames: one for React's commit, one for the browser's layout.
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        instanceRef?.current?.fitView(FIT_VIEW_OPTIONS);
      });
    });
    setTimeout(() => {
      setLoading(false);
    }, 1000);
  };

  // Re-fit when the canvas is resized so the graph always fills it.
  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    let first = true;
    const ro = new ResizeObserver(() => {
      // Skip the observer's initial synchronous callback; ``onInit``
      // already fits once the instance exists.
      if (first) {
        first = false;
        return;
      }
      if (instanceRef.current) {
        window.requestAnimationFrame(() => {
          instanceRef.current?.fitView(FIT_VIEW_OPTIONS);
        });
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const onInit = (reactFlowInstance: ReactFlowInstance) => {
    instanceRef.current = reactFlowInstance;
    fitElements();
  };

  useEffect(() => {
    if (model) {
      const node = findNodeInElement(model, res);
      if (node) {
        resetHighlight();
        highlightPath(node, !!modelName);
      }
    }
    // ``highlightPath`` reads nodes/edges via the React state setters,
    // so we deliberately don't list them in the deps — the URL
    // parameters are what should drive this effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, modelName, section]);

  useEffect(() => {
    if (instanceRef.current && (modelName || pageTab)) {
      setLoading(true);
      fitElements();
    }
  }, [instanceRef, modelName]);

  // This used ``setURLSearchParams({})``, which replaced the
  // whole query string and therefore deleted the outer ``?tab=lineage``
  // that selected this page.  Clicking empty canvas in the graph
  // bounced the user back to Alerts.  Clear only the keys this
  // component owns (``model`` and ``section``) and leave ``tab`` alone.
  const clearHighlightParams = useCallback(() => {
    setURLSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.delete('model');
      next.delete('section');
      return next;
    });
  }, [setURLSearchParams]);

  const onPaneClick = useCallback(() => {
    if (!disableClick) {
      resetHighlight();
      clearHighlightParams();
    }
  }, [disableClick, clearHighlightParams]);

  const onNodeDragStop = (_: ReactMouseEvent, node: Node) => {
    const nodePosition = elementMapping[node.data?.id as string];
    if (typeof nodePosition !== 'number') return;
    setNodes((current) => {
      const next = [...current];
      next[nodePosition] = node;
      return next;
    });
  };

  // onNodesChange / onEdgesChange are forwarded from useNodesState /
  // useEdgesState and handle selection / removal / position changes.
  // We don't need a custom onEdgesChange — reactflow v11 handles
  // edge deletion via the third tuple element.

  if (pathname === '/tables' && !modelName) {
    return <div className="layoutFlow" ref={containerRef} />;
  }

  return (
    <div className="layoutFlow" ref={containerRef}>
      {loading ? null : (
        <ReactFlowProvider>
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onInit={onInit}
            onNodesChange={onNodesChange as (changes: NodeChange[]) => void}
            onEdgesChange={onEdgesChange as (changes: EdgeChange[]) => void}
            snapToGrid
            snapGrid={[15, 15]}
            zoomOnScroll={false}
            onPaneClick={onPaneClick}
            onNodeClick={(_event, element) => {
              if (!disableClick && isNode(element)) {
                resetHighlight();
                highlightPath(element, false);
                // Merge instead of replace so the outer
                // ``?tab`` (the page selector) survives; the inner
                // tab strip lives on ``section``.
                setURLSearchParams((prev) => {
                  const next = new URLSearchParams(prev);
                  next.set('model', element.data?.id as string);
                  next.set('section', ModelTabs.ANOMALIES);
                  return next;
                });
              }
            }}
            onNodeDragStop={onNodeDragStop}
            connectionLineType={ConnectionLineType.SmoothStep}
            nodeTypes={nodeTypes}
            fitView
            fitViewOptions={FIT_VIEW_OPTIONS}
            minZoom={0.2}
            maxZoom={2}
          >
            <Controls position="top-right" showInteractive={false} />
          </ReactFlow>
        </ReactFlowProvider>
      )}
    </div>
  );
}

export default FlowGraph;
