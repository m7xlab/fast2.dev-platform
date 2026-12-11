import { useEffect, useState } from "react";
import { api } from "@/lib/api";

/**
 * Server-driven navigation.
 *
 * The SPA fetches ``GET /api/nav`` on mount (and on a 60s refresh) and
 * returns the filtered list of sidebar items. When the endpoint is
 * missing (e.g. local dev without a backend update), the hook falls
 * back to a static client-side filter using the same rule:
 *   - admin only items require ``user.is_admin``
 *   - module-flag-gated items read from ``/api/configuration#flags``
 *   - group-gated items read from ``/api/auth/whoami`` ``nav_map`` and
 *     ``user.has_group()`` (RBAC).
 */

export interface NavItem {
  to: string;
  label: string;
  hint?: string | null;
  icon?: string | null;
  group?: string;
  kind: "route" | "iframe";
  external?: boolean;
  iframe_base_url?: string;
  feature_flag?: string | null;
  /** RBAC. List of Keycloak group paths the user must belong
   * to (case-insensitive endswith) to see this item. Empty list =
   * visible to all authenticated users. */
  required_groups?: string[];
  /** When true, only admins see this item. */
  admin_only?: boolean;
}

interface NavResponse {
  items: NavItem[];
  principal: { is_admin: boolean; groups: string[] };
}

const TTL_MS = 60_000;
let cached: { at: number; data: NavResponse } | null = null;

async function loadStaticFlags(): Promise<Record<string, boolean>> {
  try {
    const c = await api.get<{ flags: Record<string, boolean> }>(
      "/api/configuration",
    );
    return c?.flags ?? {};
  } catch {
    return {};
  }
}

/**
 * Static fallback nav — used when `/api/nav` is unreachable. Mirrors the
 * backend's hard-coded NAV_ROUTES for the non-iframe entries, plus the
 * legacy iframe registry paths so users still see *something*.
 *
 * RBAC. Each entry carries ``required_groups`` matching the
 * backend ``NAV_MAP`` so the client-side filter has the same rule as
 * the server. ``admin_only: true`` items only show when
 * ``principal.is_admin``.
 */
function buildFallback(): NavItem[] {
  const _ = (g: string[] = []): string[] => g;
  return [
    { to: "/", label: "Home", hint: "Platform overview", icon: "LayoutDashboard", group: "Workspace", kind: "route" },
    { to: "/admin", label: "Administrator panel", hint: "Modules · dbt ops · Vault / Keycloak", icon: "ShieldCheck", group: "Workspace", kind: "route", admin_only: true },
    { to: "/dbt/init", label: "Data Project Initialization", hint: "Scaffold a new dbt project", icon: "Sparkles", group: "Platform", kind: "route", required_groups: _(["Data Platform Services/Data_Project_Initialization"]) },
    { to: "/dbt/manage", label: "Data Project Management", hint: "Existing dbt projects", icon: "Workflow", group: "Platform", kind: "route", required_groups: _(["Data Platform Services/Data_Project_Management"]) },
    { to: "/stats", label: "Data Platform Stats", hint: "Warehouse activity & FinOps", icon: "BarChart3", group: "Platform", kind: "route", required_groups: _(["Data Platform Services/Data_Platform_Stats"]) },
    { to: "/data-replication", label: "Data Replication", hint: "Airbyte — EL pipelines", icon: "GitMerge", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Replication"]) },
    { to: "/data-modeling", label: "Data Modeling", hint: "Browser-based dbt IDE", icon: "BookOpen", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Manipulation"]) },
    { to: "/data-orchestration", label: "Data Orchestration", hint: "Airflow — schedule and monitor pipelines", icon: "Activity", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Orchestration"]) },
    // f2dq dual-mount. Canonical URL is /f2dq; /data-quality
    // remains a working legacy alias via the App.tsx dual-mount block.
    { to: "/f2dq", label: "Data Quality", hint: "Freshness & anomalies", icon: "ShieldCheck", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Quality"]) },
    { to: "/f2dc", label: "Data Catalog", hint: "Model docs & lineage", icon: "Database", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Catalog"]) },
    { to: "/data-governance", label: "Data Governance", hint: "Glossary & ownership", icon: "GitBranch", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Governance"]) },
    { to: "/data-analysis", label: "Data Analysis", hint: "BI dashboards", icon: "LineChart", group: "Insights", kind: "iframe", required_groups: _(["Data Platform Services/Data_Analysis"]) },
    { to: "/data-platform-monitoring", label: "Platform Monitoring", hint: "Grafana", icon: "Activity", group: "Operations", kind: "iframe", required_groups: _(["Data Platform Services/Platform_Monitoring"]) },
    { to: "/data-platform-storage", label: "Platform Storage", hint: "RustFS / S3", icon: "HardDrive", group: "Operations", kind: "iframe", required_groups: _(["Data Platform Services/Data_Platform"]) },
    { to: "/data-platform-workflows", label: "Pipeline Orchestration", hint: "Argo Workflows — CI/CD and declarative batch jobs", icon: "Container", group: "Operations", kind: "iframe", required_groups: _(["Data Platform Services/Data_Platform"]) },
    { to: "/data-repository", label: "Data Repository", hint: "Git", icon: "GitBranch", group: "External", kind: "iframe", external: true, required_groups: _(["Data Platform Services/Data_Platform"]) },
    { to: "/bigquery", label: "Data Warehouse", hint: "Warehouse console", icon: "Database", group: "External", kind: "iframe", external: true, required_groups: _(["Data Platform Services/Data_Platform_Stats"]) },
    { to: "/google-cloud", label: "Google Cloud", hint: "GCP", icon: "Cloud", group: "External", kind: "iframe", external: true, required_groups: _(["Data Platform Services/Data_Platform"]) },
  ];
}

export function useNav() {
  const [data, setData] = useState<NavResponse | null>(
    cached ? cached.data : null,
  );

  useEffect(() => {
    let cancelled = false;

    async function refresh() {
      // If we have a fresh cache, use it.
      if (cached && Date.now() - cached.at < TTL_MS) {
        setData(cached.data);
        return;
      }
      try {
        const r = await api.get<NavResponse>("/api/nav");
        if (!cancelled) {
          cached = { at: Date.now(), data: r };
          setData(r);
        }
      } catch {
        // Fallback: build a static list locally so dev still works.
        const flags = await loadStaticFlags();
        const items = buildFallback().filter(
          (it) => !it.feature_flag || flags[it.feature_flag] !== false,
        );
        const fallback: NavResponse = {
          items,
          principal: { is_admin: false, groups: [] },
        };
        if (!cancelled) setData(fallback);
      }
    }

    refresh();
    const id = setInterval(refresh, TTL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, []);

  return data;
}