/* f2dc SPA — tier 1: data.

   Fetches the project data dict (the site is served over HTTP), in priority
   order:
     1. <gzUrl> — the gzipped payload, decompressed in-browser via
        the native DecompressionStream. Keeps the transfer small on large
        projects.
     2. <jsonUrl> — uncompressed fallback (e.g. no DecompressionStream).

   The URLs are supplied by the host app via window.f2dcSpaData
   ({ gzUrl, jsonUrl }); the built-in defaults keep this module usable
   standalone. Exports loadData() → Promise<DATA>. The shape is normalized so
   the service and ui tiers never have to null-check the top-level keys. No
   build step. */

var EMPTY_HEALTH = { enabled: false, dimensions: {}, testResults: null, note: "" };
var EMPTY = { metadata: {}, nodes: {}, lineage: {}, columnLineage: {}, erd: {}, tree: { byDatabase: {} }, health: EMPTY_HEALTH };

function normalize(data) {
  var d = data || {};
  var health = d.health || {};
  return {
    metadata: d.metadata || {},
    nodes: d.nodes || {},
    lineage: d.lineage || {},
    columnLineage: d.columnLineage || {},
    erd: (d.erd && d.erd.nodes) ? d.erd : { nodes: [], edges: [] },
    tree: (d.tree && d.tree.byDatabase) ? d.tree : { byDatabase: {} },
    readme: d.readme || "",
    health: {
      enabled: !!health.enabled,
      dimensions: health.dimensions || {},
      testResults: health.testResults || null,
      note: health.note || "",
    },
  };
}

async function fetchGzipped(url) {
  var res = await fetch(url);
  if (!res.ok) throw new Error("not ok");
  var stream = res.body.pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).json();
}

async function fetchJson(url) {
  var res = await fetch(url);
  if (!res.ok) throw new Error("not ok");
  return res.json();
}

async function fetchData() {
  var cfg = window.f2dcSpaData || {};
  var gzUrl = cfg.gzUrl || "f2dc-data.json.gz";
  var jsonUrl = cfg.jsonUrl || "f2dc-data.json";
  if (typeof DecompressionStream !== "undefined") {
    try { return await fetchGzipped(gzUrl); } catch (e) { /* fall through */ }
  }
  try { return await fetchJson(jsonUrl); } catch (e) { /* fall through */ }
  return EMPTY;
}

export async function loadData() {
  var data = await fetchData();
  // Expose the raw dict on window for the React Flow graph bundle, which is a
  // separate app that reads window.f2dcData when the SPA mounts a graph.
  window.f2dcData = data;
  return normalize(data);
}
