import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import fs from "node:fs";

/**
 * f2dq dev mock.
 *
 * The frontend's /api/* calls normally hit the FastAPI control-plane
 * backend (port 18181 inside the dev container, 8080 in the pod). When
 * developing the UI in isolation we want:
 *
 *   1. Auth bypass so the SPA renders past AuthGate without a real
 *      Keycloak session.
 *   2. Read the project's JSON artefacts from a local directory
 *      (default: /tmp/dbt-dev/<project>/) so the UI has real data
 *      without needing the dbt pipeline to be running.
 *   3. Stub every other /api/* call the SPA bootstrap makes
 *      (branding, modules, nav-sections, profile, iframes/specs, …)
 *      with a harmless empty payload so the SPA doesn't blow up
 *      before the f2dq route is reached.
 *
 * Set ``F2DQ_DEV_ARTEFACT_DIR`` to a different artefacts root.
 * Disable the whole mock with ``F2DQ_DEV_MOCK=0``.
 */

const ARTEFACT_DIR =
  process.env.F2DQ_DEV_ARTEFACT_DIR || "/tmp/dbt-dev";
const MOCK_ENABLED = process.env.F2DQ_DEV_MOCK !== "0";

function sendJson(res: any, status: number, body: unknown) {
  res.statusCode = status;
  res.setHeader("content-type", "application/json; charset=utf-8");
  res.setHeader("access-control-allow-origin", "*");
  res.end(JSON.stringify(body));
}

function readJson(p: string): unknown {
  try {
    return JSON.parse(fs.readFileSync(p, "utf-8"));
  } catch {
    return null;
  }
}

function mapArtefactToFile(artefact: string): string | null {
  const map: Record<string, string> = {
    overview: "overview.json",
    alerts: "alerts.json",
    monitored: "monitored.json",
    samples: "table_samples.json",
    tests: "tests_history.json",
    metadata: "metadata.json",
    manifest: "dbt_manifest.json",
    "tables-index": "tables_index.json",
    "tables-index.json": "tables_index.json",
  };
  return map[artefact] ?? null;
}

function summariseProject(name: string) {
  const dir = path.join(ARTEFACT_DIR, name);
  const meta = readJson(path.join(dir, "metadata.json")) || {};
  const tablesIndex = readJson(path.join(dir, "tables_index.json")) || { tables: [] };
  const alerts = readJson(path.join(dir, "alerts.json")) || [];
  const tests = readJson(path.join(dir, "tests_history.json")) || [];
  const tIndex = tablesIndex as {
    tables: Array<{ schema_change_count?: number; alert_count?: number; failed_test_count?: number }>;
  };
  return {
    name,
    path: `/data/projects/${name}`,
    enabled: true,
    cron: "0 6 * * *",
    last_run_at: (meta as { generated_at?: string }).generated_at ?? new Date().toISOString(),
    last_status: "success",
    last_error: null,
    alert_count: Array.isArray(alerts)
      ? alerts.length
      : alerts && typeof alerts === "object"
        ? Object.values(alerts as Record<string, unknown>).reduce(
            (acc: number, v) => acc + (Array.isArray(v) ? v.length : 0),
            0,
          )
        : 0,
    // Prefer overview schema_change rows when present (matches registry).
    schema_drift_count: (() => {
      const overview = readJson(path.join(dir, "overview.json"));
      if (Array.isArray(overview)) {
        const n = overview.filter(
          (r: { type?: string }) => r?.type === "schema_change",
        ).length;
        if (n) return n;
      }
      return (
        tIndex.tables?.reduce((acc, t) => acc + (t.schema_change_count ?? 0), 0) ??
        0
      );
    })(),
    test_count: Array.isArray(tests)
      ? tests.length
      : tests && typeof tests === "object"
        ? Object.values(tests as Record<string, unknown>).reduce(
            (acc: number, v) => acc + (Array.isArray(v) ? v.length : 0),
            0,
          )
        : 0,
  };
}

function handleF2dq(req: any, res: any, url: string) {
  // /api/f2dq/projects
  if (url === "/api/f2dq/projects" || url.startsWith("/api/f2dq/projects?")) {
    const entries = fs.existsSync(ARTEFACT_DIR)
      ? fs
          .readdirSync(ARTEFACT_DIR, { withFileTypes: true })
          .filter((d) => d.isDirectory())
          .map((d) => summariseProject(d.name))
      : [];
    return sendJson(res, 200, entries);
  }

  // /api/f2dq/projects/<name>[/<artefact>]
  const m = url.match(/^\/api\/f2dq\/projects\/([^/?]+)(\/.*)?$/);
  if (m) {
    const name = decodeURIComponent(m[1]);
    const tail = m[2] || "";
    const dir = path.join(ARTEFACT_DIR, name);

    if (!fs.existsSync(dir)) {
      return sendJson(res, 404, { detail: "Project not found" });
    }

    if (tail === "" || tail === "/") {
      return sendJson(res, 200, summariseProject(name));
    }

    if (tail === "/regen-status") {
      return sendJson(res, 200, {
        status: "success",
        started_at: null,
        finished_at: null,
        error: null,
      });
    }

    // /api/f2dq/projects/<name>/<artefact>
    const artefact = tail.replace(/^\//, "").replace(/\.json$/, "");
    const filename = mapArtefactToFile(artefact);
    if (filename) {
      const f = path.join(dir, filename);
      if (fs.existsSync(f)) {
        const body = fs.readFileSync(f, "utf-8");
        res.statusCode = 200;
        res.setHeader("content-type", "application/json; charset=utf-8");
        res.setHeader("access-control-allow-origin", "*");
        return res.end(body);
      }
      return sendJson(res, 404, { detail: `Artefact ${filename} not found` });
    }
  }

  return sendJson(res, 404, { detail: "Not found" });
}

function f2dqDevMockPlugin() {
  return {
    name: "f2dq-dev-mock",
    configureServer(server: any) {
      if (!MOCK_ENABLED) return;

      server.middlewares.use((req: any, res: any, next: any) => {
        const url: string = req.url || "";

        if (url === "/api/configuration" || url.startsWith("/api/configuration?")) {
          return sendJson(res, 200, {
            app: {
              name: "fast2dev-control-plane",
              env: "development",
              auth_bypass: true,
            },
            features: {},
          });
        }

        if (url.startsWith("/api/f2dq/")) {
          return handleF2dq(req, res, url);
        }

        if (url.startsWith("/api/")) {
          // Generic stub: any other bootstrap call returns an empty
          // payload so the SPA can finish its mount.
          return sendJson(res, 200, []);
        }

        return next();
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), f2dqDevMockPlugin()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    port: 5173,
    host: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:18181",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    chunkSizeWarningLimit: 1024,
  },
});
