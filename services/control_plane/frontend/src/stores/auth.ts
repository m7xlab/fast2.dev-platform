import { create } from "zustand";

/**
 * Identity model consumed by the SPA.
 *
 * Populated from ``GET /api/auth/me`` which returns
 * ``{principal: Principal, user: dict}``. ``AuthBootstrap`` (App.tsx)
 * unwraps and reshapes the principal into this flat shape so the rest of
 * the SPA can use ``user.groups`` / ``user.roles`` / ``user.is_admin``
 * directly.
 */

/**
 * Capability role for the f2dq / f2dc feature set. The backend exposes
 * it as ``app_role`` on ``/api/auth/me`` (derived from the Keycloak
 * Access Management groups + realm roles — see
 * ``app/security/keycloak.py: Principal.app_role``). The SPA only uses
 * it to decide which controls to render; every gate is enforced again
 * server-side (`require_can_run` / `require_admin`).
 *
 *   administrators — Run now, Remove, edit schedule
 *   users          — Run now only
 *   viewers        — Open only
 */
export type AppRole = "administrators" | "users" | "viewers";

/**
 * Fallback derivation when ``app_role`` is absent from the payload
 * (older backend, or the synthetic dev-bypass user). Mirrors the server
 * rule exactly: admin → administrators, realm role User → users,
 * otherwise viewers (least privilege).
 */
export function deriveAppRole(u: {
  is_admin?: boolean;
  roles?: string[];
} | null): AppRole {
  if (!u) return "viewers";
  if (u.is_admin) return "administrators";
  const roles = (u.roles ?? []).map((r) => r.trim().toLowerCase());
  if (roles.includes("consoleadmin") || roles.includes("admin")) {
    return "administrators";
  }
  if (roles.includes("user")) return "users";
  if (roles.includes("viewer")) return "viewers";
  return "viewers";
}

export interface AuthUser {
  sub: string;
  username: string;
  email?: string;
  first_name?: string;
  last_name?: string;
  avatar_url?: string;
  /** True when the User row has avatar_data stored.
   *  Mirrors /api/auth/me's `user.has_avatar_data`. Lets the SPA pick
   *  between the custom photo and the Keycloak gravatar without an
   *  extra round-trip. */
  has_avatar_data?: boolean;
  /** Group paths from the JWT, e.g. ``/data-platform/admins``. */
  groups: string[];
  /** Realm + client roles from the JWT. */
  roles: string[];
  is_admin: boolean;
  /** ``app_role`` from /api/auth/me; derived from roles/groups when absent. */
  app_role?: AppRole;
}

/**
 * Pick the avatar the SPA should render.
 *
 * A custom upload lives on the User row (`avatar_data`) and is served
 * from `/api/profile/avatar/{id}`. The JWT principal always carries a
 * Keycloak picture or Gravatar identicon, so that URL must not override
 * a saved photo — otherwise a refresh paints the default gravatar even
 * though the bytes are still in Postgres.
 */
export function resolveAvatarUrl(
  principalAvatar: string | null | undefined,
  user:
    | {
        id?: number | null;
        avatar_url?: string | null;
        has_avatar_data?: boolean;
      }
    | null
    | undefined,
): string | undefined {
  if (user?.has_avatar_data) {
    const stored = user.avatar_url ?? "";
    if (stored.startsWith("/api/profile/avatar/")) return stored;
    if (typeof user.id === "number") return `/api/profile/avatar/${user.id}`;
  }
  return user?.avatar_url || principalAvatar || undefined;
}

interface AuthState {
  user: AuthUser | null;
  setUser: (u: AuthUser | null) => void;
  hasGroup: (g: string) => boolean;
}

export const useAuth = create<AuthState>((set, get) => ({
  user: null,
  setUser: (u) => set({ user: u }),
  hasGroup: (g) => {
    const u = get().user;
    if (!u) return false;
    if (u.is_admin) return true;
    const needle = g.replace(/^\//, "").toLowerCase();
    return (u.groups ?? []).some((raw) => {
      const norm = raw.replace(/^\//, "").toLowerCase();
      return norm === needle || norm.endsWith("/" + needle);
    });
  },
}));

/**
 * Current ``AppRole`` for the signed-in user. Unauthenticated renders as
 * ``viewers`` (least privileged) so a cold bootstrap never flashes
 * admin controls.
 */
export function useAppRole(): AppRole {
  const user = useAuth((s) => s.user);
  if (!user) return "viewers";
  return user.app_role ?? deriveAppRole(user);
}

/**
 * f2dq / f2dc capability matrix as consumed by the project cards and
 * detail routes. Mirrors the backend guards (``require_can_run`` /
 * ``require_admin``) — hiding the control is a convenience, the server
 * re-checks every mutation.
 *
 *   administrators — canRun + canRemove + canEditSchedule
 *   users          — canRun
 *   viewers        — none of the three (Open/read only)
 */
export interface Capabilities {
  canRun: boolean;
  canRemove: boolean;
  canEditSchedule: boolean;
  /** dbt Project Management — edit config files / publish / rename. */
  canEditConfigs: boolean;
}

export function useCapabilities(): Capabilities {
  const role = useAppRole();
  return {
    canRun: role === "administrators" || role === "users",
    canRemove: role === "administrators",
    canEditSchedule: role === "administrators",
    // dbt Project Management matrix: Administrators AND Users edit and
    // publish; Viewers are read-only (mirrors require_can_edit server-side).
    canEditConfigs: role === "administrators" || role === "users",
  };
}
