import { useEffect, lazy, Suspense } from "react";
import { Routes, Route, Navigate, useParams, useLocation } from "react-router-dom";
import { AppShell } from "@/layouts/AppShell";
import { AuthGate } from "@/components/AuthGate";
import { Home } from "@/routes/Home";
import { Login } from "@/routes/Login";
import { DataQuality } from "@/routes/DataQuality";
import { QualityPicker } from "@/routes/QualityPicker";
import { QualityProjectDetail } from "@/routes/QualityProjectDetail";
import { CatalogPicker } from "@/routes/CatalogPicker";
import { CatalogProjectDetail } from "@/routes/CatalogProjectDetail";
import { DbtProjects } from "@/routes/DbtProjects";
import { Integrations } from "@/routes/Integrations";
import { Profile } from "@/routes/Profile";
import { Configuration } from "@/routes/Configuration";
import { Admin } from "@/routes/Admin";
import { IframePage, IframePageForCustom } from "@/routes/IframePage";
import { VaultPage } from "@/routes/Vault";
import { api, tokens } from "@/lib/api";
import { resolveAvatarUrl, useAuth } from "@/stores/auth";
import { useUi } from "@/stores/ui";

const Stats = lazy(() => import("@/routes/Stats").then((m) => ({ default: m.Stats })));
const DataStreaming = lazy(() => import("@/routes/DataStreaming").then((m) => ({ default: m.DataStreaming })));

// Proactively seed the in-memory access token on cold
// SPA load. After the OIDC callback the browser has the HttpOnly
// cookies set; ``/api/auth/refresh`` with ``credentials: "include"``
// returns the access_token in JSON which we drop into the
// ``tokens.access`` in-memory store. Subsequent requests carry the
// ``Authorization: Bearer …`` header without needing the cookie.
async function seedAccessTokenFromRefreshCookie(): Promise<boolean> {
  try {
    const res = await fetch("/api/auth/refresh", {
      method: "POST",
      credentials: "include",
      headers: { Accept: "application/json" },
    });
    // 401 on /login is the expected "no refresh cookie yet" case — don't
    // log it. Other failures (network / 5xx) are still surfaced so we can
    // diagnose them in DevTools.
    if (!res.ok) {
      if (res.status === 401) return false;
      throw new Error(`/api/auth/refresh returned ${res.status}`);
    }
    const data = (await res.json()) as {
      access_token?: string;
      expires_in?: number;
    };
    if (data?.access_token) {
      tokens.setAccess(
        data.access_token,
        typeof data.expires_in === "number"
          ? data.expires_in
          : 60 * 60 * 8,
      );
      return true;
    }
    return Boolean(tokens.access);
  } catch {
    return false;
  }
}

function AuthBootstrap({ children }: { children: React.ReactNode }) {
  const setUser = useAuth((s) => s.setUser);
  const setAuthBypass = useUi((s) => s.setAuthBypass);
  const setAppEnv = useUi((s) => s.setAppEnv);
  const setAuthResolved = useUi((s) => s.setAuthResolved);
  const setThemePreference = useUi((s) => s.setThemePreference);
  const applyEffectiveTheme = useUi((s) => s.applyEffectiveTheme);
  const authResolved = useUi((s) => s.authResolved);

  // Bootstrap order: configuration first (cheap), then the
  // /me bootstrap (which itself seeds the in-memory access token from the
  // HttpOnly refresh cookie). We flip ``authResolved`` only AFTER both
  // have settled so AuthGate never sees a "no user + no token" snapshot
  // in the middle of a successful OIDC round-trip (the old behaviour
  // bounced the user back to /login even though the cookies were valid
  // and /me was about to succeed).
  useEffect(() => {
    let cancelled = false;
    (async () => {
      // 1) Configuration — sets the bypass flag.
      try {
        const c = await api.get<{
          app: { auth_bypass?: boolean; env?: string };
        }>("/api/configuration");
        if (cancelled) return;
        setAuthBypass(Boolean(c?.app?.auth_bypass));
        setAppEnv(String(c?.app?.env ?? ""));
      } catch {
        /* anonymous endpoint; tolerate failure */
      }

      // 2) Auth bootstrap — seed the in-memory token from the refresh
      // cookie (if any), then fetch /me. We don't set authResolved until
      // BOTH steps settle so AuthGate can't race past us.
      try {
        const haveToken =
          tokens.access || (await seedAccessTokenFromRefreshCookie());
        if (haveToken && !cancelled) {
          const resp = await api
            .get<{
              principal: any;
              user: any;
              is_admin?: boolean;
              normalized_groups?: string[];
              app_role?: "administrators" | "users" | "viewers";
            }>("/api/auth/me")
            .catch(() => null);
          if (cancelled) return;
          if (resp) {
            const p = resp?.principal ?? {};
            const u = resp?.user ?? {};
            const name: string | undefined = p.name || undefined;
            const [first, ...rest] = (name ?? "").split(" ");
            const roles: string[] = Array.isArray(p?.realm_roles)
              ? p.realm_roles
              : [];
            const groups: string[] = Array.isArray(resp?.normalized_groups)
              ? resp!.normalized_groups!
              : Array.isArray(p?.group_paths)
                ? p.group_paths
                : [];
            const backendIsAdmin = Boolean(resp?.is_admin);
            const clientHeuristic =
              roles.some((r) => r.toLowerCase() === "admin") ||
              groups.some(
                (g) =>
                  g.toLowerCase().endsWith("/admin") ||
                  g.toLowerCase().endsWith("/administrators"),
              );
            setUser({
              sub: p.sub ?? u.id ?? "",
              username: p.username ?? u.preferred_username ?? "",
              email: p.email ?? u.email ?? undefined,
              first_name: first || u.first_name || undefined,
              last_name: rest.join(" ") || u.last_name || undefined,
              avatar_url: resolveAvatarUrl(p.avatar_url, u),
              has_avatar_data: Boolean(u?.has_avatar_data),
              groups,
              roles,
              is_admin: backendIsAdmin || clientHeuristic,
              // Capability role for f2dq/f2dc (Administrators / Users /
              // Viewers), derived server-side from the Keycloak identity.
              // When absent (older backend) useAppRole falls back to
              // deriveAppRole(roles / is_admin).
              app_role: resp.app_role,
            });
          }
        }
      } catch {
        /* network/transient — fall through; AuthGate will show /login */
      }

      if (!cancelled) setAuthResolved(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [setAuthBypass, setAppEnv, setAuthResolved, setUser]);

  // Hydrate the theme preference from /api/profile so the
  // choice follows the user across browsers. We only PATCH when the
  // user is signed in; anonymous visitors fall back to localStorage
  // (set by the pre-paint inline script in index.html).
  useEffect(() => {
    if (!authResolved) return;
    if (!tokens.access) return;
    api
      .get<{ preferences?: { theme_preference?: string; theme?: string } }>(
        "/api/profile",
      )
      .then((p) => {
        const pref =
          p?.preferences?.theme_preference ?? p?.preferences?.theme ?? null;
        if (pref === "light" || pref === "dark" || pref === "system") {
          setThemePreference(pref);
          applyEffectiveTheme();
        }
      })
      .catch(() => {
        /* anonymous / 401 — keep the localStorage default */
      });
  }, [authResolved, setThemePreference, applyEffectiveTheme]);

  // When the user has selected ``system``, listen for OS-level
  // ``prefers-color-scheme`` flips and update the applied theme live.
  // This handles the common "user opens the SPA, then plugs into an
  // external display with a different brightness profile" scenario.
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const handler = () => {
      const pref = useUi.getState().themePreference;
      if (pref === "system") applyEffectiveTheme();
    };
    // Safari < 14 uses addListener; modern browsers use addEventListener.
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", handler);
      return () => mql.removeEventListener("change", handler);
    }
    mql.addListener(handler);
    return () => mql.removeListener(handler);
  }, [applyEffectiveTheme]);

  // Note: the legacy second ``useEffect`` (auth-resolved →
  // /me fetch) was removed; the single combined bootstrap above now
  // owns the configuration fetch, the in-memory token seed, the /me
  // fetch and the dev-bypass user synthesis in one ordered sequence.
  // This eliminates the race where ``authResolved`` flipped before the
  // token had been seeded from the HttpOnly refresh cookie, which used
  // to bounce users back to /login mid-oidc-round-trip.

  // Dev-bypass user synthesis — runs only when the backend has
  // DISABLE_AUTH_FOR_DEV=true and the bootstrap hasn't produced a real
  // user. Kept as a separate effect so we don't repeat the bypass
  // configuration on every render.
  useEffect(() => {
    if (!authResolved) return;
    if (tokens.access) return;
    const bypass = useUi.getState().authBypass;
    if (!bypass) return;
    const existing = useAuth.getState().user;
    if (existing) return;
    setUser({
      sub: "dev-bypass",
      username: "dev-admin",
      email: "dev@local",
      first_name: "Dev",
      last_name: "Admin",
      avatar_url: undefined,
      has_avatar_data: undefined,
      groups: [
        "data-platform-services/admins",
        "data-platform-services/users",
        "Data Platform Services/Data_Replication",
        "Data Platform Services/Data_Streaming",
        "Data Platform Services/Data_Manipulation",
        "Data Platform Services/Data_Orchestration",
        "Data Platform Services/Data_Quality",
        "Data Platform Services/Data_Catalog",
        "Data Platform Services/Data_Platform",
        "Data Platform Services/Data_Platform_Stats",
        "Data Platform Services/Data_Project_Initialization",
        "Data Platform Services/Data_Project_Management",
      ],
      roles: ["admin", "offline_access"],
      is_admin: true,
      app_role: "administrators",
    });
  }, [authResolved, setUser]);

  return <>{children}</>;
}

/**
 * Mount list of iframe paths. The key MUST match the `path` field on
 * `/api/iframes/specs` and the `to` field on the sidebar NavItem.
 *
 * Add new iframe routes here in lockstep with both:
 *   - `app/routers/iframes.py` IFRAMES list
 *   - `frontend/src/layouts/AppShell.tsx` NAV definition
 */
const IFRAME_PATHS = [
  // Platform (dbt-related)
  "/data-modeling",
  // Insights (iframe embeds)
  "/data-replication",
  "/data-streaming",
  "/data-orchestration",
  "/data-governance",
  "/data-analysis",
  // Operations
  "/data-platform-monitoring",
  "/data-platform-storage",
  "/data-platform-workflows",
  // External links (Data Repository / BigQuery / Google Cloud) are plain
  // ``<a target="_blank">`` hyperlinks in the sidebar — not SPA iframe
  // routes — so they are intentionally omitted here.
  // /vault now mounts a dedicated VaultPage (same-origin proxy
  // iframe) instead of falling through to the IframePage route, which
  // would otherwise pick up the legacy ``VAULT_BASE_URL`` and load the
  // unreachable ``vault.data.fast2.dev`` hostname.
];

function CatalogViewRedirect() {
  const { name = "" } = useParams<{ name: string }>();
  const { hash } = useLocation();
  return <Navigate to={`/f2dc/${encodeURIComponent(name)}${hash}`} replace />;
}

export function App() {
  return (
    <AuthBootstrap>
      <Routes>
        <Route path="/login" element={<Login />} />

        <Route
          element={
            <AuthGate>
              <AppShell />
            </AuthGate>
          }
        >
          <Route index element={<Home />} />

          {/* dbt Projects — split into two routes for the modernized sidebar */}
          <Route path="dbt/init/*" element={<DbtProjects initialView="init" />} />
          <Route path="dbt/manage/*" element={<DbtProjects initialView="manage" />} />
          <Route path="dbt/*" element={<DbtProjects initialView="manage" />} />

          {/* f2dq dual-mount. /f2dq is the canonical SPA route
              (URL the sidebar links to + the URL the back-button uses);
              /data-quality and /data-quality/:name remain as legacy
              aliases so any bookmarks or older internal links keep
              working unchanged. /dq still loads the legacy table-style
              DataQuality page (untouched). */}
          <Route path="f2dq" element={<QualityPicker />} />
          <Route path="f2dq/:name" element={<QualityProjectDetail />} />
          <Route path="data-quality" element={<QualityPicker />} />
          <Route path="data-quality/:name" element={<QualityProjectDetail />} />
          {/* legacy table-style page preserved at /dq */}
          <Route path="dq" element={<DataQuality />} />
          {/* f2dc dual-mount (mirrors the f2dq layout).
              /f2dc and /f2dc/:name are the canonical SPA routes; the
              legacy /:name/view links redirect to /f2dc/:name.
              /data-catalog and /data-catalog/:name remain as user-facing
              aliases so any bookmarks or older internal links keep
              working. /dc redirects to /data-catalog. */}
          <Route path="f2dc" element={<CatalogPicker />} />
          <Route path="f2dc/:name" element={<CatalogProjectDetail />} />
          <Route path="f2dc/:name/view" element={<CatalogViewRedirect />} />
          <Route path="data-catalog" element={<CatalogPicker />} />
          <Route path="data-catalog/:name" element={<CatalogProjectDetail />} />
          <Route path="data-catalog/:name/view" element={<CatalogViewRedirect />} />
          <Route path="dc/*" element={<Navigate to="/data-catalog" replace />} />
          <Route
            path="stats/*"
            element={
              <Suspense fallback={<div className="p-6 text-sm text-muted-foreground">Loading…</div>}>
                <Stats />
              </Suspense>
            }
          />
          <Route
            path="data-streaming/init"
            element={
              <Suspense fallback={<div className="p-6 text-sm text-muted-foreground">Loading…</div>}>
                <DataStreaming />
              </Suspense>
            }
          />
          <Route path="integrations/*" element={<Integrations />} />
          <Route path="profile" element={<Profile />} />
          <Route path="configuration" element={<Configuration />} />
          <Route path="admin/*" element={<Admin />} />

          {/* Same-origin Vault iframe (admin-only). Mounted as
              its own route so it doesn't fall through to the
              IframePage catch-all (which would otherwise hit the
              broken ``vault.data.fast2.dev`` URL via the legacy
              VAULT_BASE_URL env). The backend ``/api/vault-proxy/*``
              serves Vault through the in-cluster reverse proxy. */}
          <Route path="vault" element={<VaultPage />} />

          {/* Iframe routes — mount external platforms.
              Each route mounts the IframePage component which reads
              /api/iframes/specs to find the base URL for the given path. */}
          {IFRAME_PATHS.map((p) => (
            <Route
              key={p}
              path={p.replace(/^\//, "") + "/*"}
              element={<IframePage path={p} />}
            />
          ))}

          {/* Custom iframe mounts registered by the admin
              panel. /api/insights/specs returns these with paths like
              ``/i/<slug>``. We mount a wildcard route so any number of
              admin-curated sites resolve without code edits. The
              component reads /api/insights/specs (same query as the
              sidebar) and finds the spec matching the current path. */}
          <Route path="i/:slug/*" element={<IframePageForCustom />} />

          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </AuthBootstrap>
  );
}
