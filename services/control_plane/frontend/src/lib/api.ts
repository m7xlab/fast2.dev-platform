/**
 * Lightweight fetch wrapper. Same-origin /api/* calls.
 *
 * The backend stores BOTH the access token AND the
 * refresh token in HttpOnly cookies. JS can no longer read
 * ``f2d_access_token`` from ``document.cookie``, so the SPA keeps the
 * access token in a module-local in-memory store (``tokens.access``).
 *
 * Auth flow:
 *  - On cold SPA load after the OIDC callback, ``tokens.access`` is
 *    ``null``. The first API call has no Authorization header; the
 *    backend falls back to the ``f2d_access_token`` HttpOnly cookie
 *    (``get_current_principal`` reads it) so the request still
 *    succeeds. The SPA then calls ``/api/auth/refresh`` (its
 *    ``refresh_token`` cookie travels with ``credentials: "include"``),
 *    parses the JSON ``access_token``, and seeds the in-memory store.
 *  - From that point on, every request carries
 *    ``Authorization: Bearer ${tokens.access}``.
 *  - On 401 the SPA silently refreshes once via the HttpOnly refresh
 *    cookie, retries, and only bounces to /login when refresh itself
 *    fails (group-gated or bootstrap races).
 */
const DEFAULT_ACCESS_MAX_AGE = 60 * 60 * 8;

// Module-local in-memory token store. Cleared by ``tokens.clear()`` on
// logout / forced re-login, and by a hard SPA reload (in-memory state
// does not survive a reload — that's by design; we re-seed via the
// backend cookie fallback on the next /me call).
let _accessToken: string | null = null;
let _accessTokenExpiresAt: number = 0;
let _proactiveRefreshTimer: ReturnType<typeof setTimeout> | null = null;

/** Schedule a proactive refresh ~30s before the access token expires so
 * the SPA never sends a request with a stale token and never bounces the
 * user to /login because of a mid-session 401. */
function scheduleProactiveRefresh() {
  if (_proactiveRefreshTimer !== null) {
    clearTimeout(_proactiveRefreshTimer);
    _proactiveRefreshTimer = null;
  }
  if (typeof window === "undefined") return;
  const ttlMs = _accessTokenExpiresAt - Date.now();
  if (ttlMs <= 0) return;
  // 30s buffer before expiry — enough to absorb clock skew + the round
  // trip to Keycloak. Cap at 12h so we never accidentally schedule a
  // timer that outlives the page.
  const delayMs = Math.min(Math.max(ttlMs - 30_000, 1_000), 12 * 3600_000);
  _proactiveRefreshTimer = setTimeout(() => {
    void tryRefreshAccessToken();
  }, delayMs);
}

export const tokens = {
  get access(): string | null {
    return _accessToken;
  },
  set access(v: string | null) {
    _accessToken = v;
    if (v) {
      _accessTokenExpiresAt = Date.now() + DEFAULT_ACCESS_MAX_AGE * 1000;
      scheduleProactiveRefresh();
    } else {
      _accessTokenExpiresAt = 0;
      if (_proactiveRefreshTimer !== null) {
        clearTimeout(_proactiveRefreshTimer);
        _proactiveRefreshTimer = null;
      }
    }
  },
  setAccess(v: string, maxAgeSec: number) {
    _accessToken = v;
    _accessTokenExpiresAt =
      Date.now() + Math.max(60, maxAgeSec || DEFAULT_ACCESS_MAX_AGE) * 1000;
    scheduleProactiveRefresh();
  },
  clear() {
    _accessToken = null;
    _accessTokenExpiresAt = 0;
    if (_proactiveRefreshTimer !== null) {
      clearTimeout(_proactiveRefreshTimer);
      _proactiveRefreshTimer = null;
    }
  },
};

export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, body: unknown, message: string) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

/** Single-flight refresh so concurrent 401s share one /api/auth/refresh. */
let refreshInFlight: Promise<boolean> | null = null;

async function tryRefreshAccessToken(): Promise<boolean> {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    try {
      const res = await fetch("/api/auth/refresh", {
        method: "POST",
        credentials: "include",
        headers: { Accept: "application/json" },
      });
      if (!res.ok) return false;
      const data = (await res.json()) as {
        access_token?: string;
        expires_in?: number;
      };
      if (data?.access_token) {
        tokens.setAccess(
          data.access_token,
          typeof data.expires_in === "number"
            ? data.expires_in
            : DEFAULT_ACCESS_MAX_AGE,
        );
        return true;
      }
      return Boolean(tokens.access);
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

function bounceToLogin(reason: "refresh_failed" | "soft_logout" = "refresh_failed"): void {
  tokens.clear();
  if (typeof window === "undefined") return;
  if (
    !window.location.pathname.startsWith("/login") &&
    !window.location.pathname.startsWith("/api/")
  ) {
    // Non-blocking warning toast so the user understands why
    // they are being bounced. The toast lives ~4s in the corner; the
    // location.href jump happens immediately after so the toast may
    // not actually paint if the SPA is unmounted by the redirect, but
    // a refresh-then-login cycle keeps the user informed.
    try {
      // Lazy import so this module doesn't drag the whole toast store
      // into every request handler. The toast store uses zustand and
      // is React-only; calling push() outside React is safe because
      // zustand's create() is plain JS.
      void import("@/components/Toast").then((mod) => {
        mod.toast.info(
          reason === "refresh_failed"
            ? "Session expired — please sign in again."
            : "Signed out — please sign in again.",
        );
      });
    } catch {
      /* toast is best-effort */
    }
    const next = encodeURIComponent(
      window.location.pathname + window.location.search,
    );
    window.location.href = `/login?next=${next}`;
  }
}

async function request<T>(
  method: string,
  url: string,
  body?: unknown,
  init?: RequestInit,
  isRetry = false,
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const access = tokens.access;
  if (access) headers["Authorization"] = `Bearer ${access}`;

  const res = await fetch(url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "include",
    ...init,
  });

  if (res.status === 204) return undefined as unknown as T;

  const text = await res.text();
  const parsed = text ? safeJson(text) : undefined;

  if (!res.ok) {
    if (res.status === 401) {
      const isAuthEndpoint =
        url.includes("/api/auth/refresh") ||
        url.includes("/api/auth/login") ||
        url.includes("/api/auth/logout");
      // Soft endpoints: tolerate anonymous 401 without logging the user out.
      // /api/configuration is consulted during AuthBootstrap before we know
      // whether a session exists; bouncing here races the login cookie.
      const softUnauth =
        url.includes("/api/configuration") ||
        url.includes("/api/auth/config");

      if (!isRetry && !isAuthEndpoint && !softUnauth) {
        const refreshed = await tryRefreshAccessToken();
        if (refreshed) {
          return request<T>(method, url, body, init, true);
        }
        bounceToLogin("refresh_failed");
      } else if (!softUnauth && !isAuthEndpoint) {
        bounceToLogin("soft_logout");
      } else if (!softUnauth) {
        tokens.clear();
      }
    }
    throw new ApiError(
      res.status,
      parsed,
      typeof parsed === "object" && parsed && "detail" in parsed
        ? String((parsed as { detail: unknown }).detail)
        : res.statusText ||
            (res.status === 502 || res.status === 503 || res.status === 504
              ? `HTTP ${res.status}: the service did not answer in time or is restarting, try again`
              : `HTTP ${res.status}`),
    );
  }
  return parsed as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export const api = {
  get: <T>(url: string) => request<T>("GET", url),
  post: <T>(url: string, body?: unknown) => request<T>("POST", url, body),
  put: <T>(url: string, body?: unknown) => request<T>("PUT", url, body),
  patch: <T>(url: string, body?: unknown) => request<T>("PATCH", url, body),
  del: <T>(url: string) => request<T>("DELETE", url),
};

/* ---------------- PKCE helpers used by auth flow ---------------- */

export async function buildAuthorizeUrl(args: {
  authorizationEndpoint: string;
  clientId: string;
  redirectUri: string;
  codeVerifier: string;
  state: string;
  scope: string;
}): Promise<string> {
  const codeChallenge = base64UrlEncode(await sha256(args.codeVerifier));
  const u = new URL(args.authorizationEndpoint);
  u.searchParams.set("response_type", "code");
  u.searchParams.set("client_id", args.clientId);
  u.searchParams.set("redirect_uri", args.redirectUri);
  u.searchParams.set("scope", args.scope);
  u.searchParams.set("state", args.state);
  u.searchParams.set("code_challenge", codeChallenge);
  u.searchParams.set("code_challenge_method", "S256");
  return u.toString();
}

function sha256(input: string): Promise<ArrayBuffer> {
  const buf = new TextEncoder().encode(input);
  return crypto.subtle.digest("SHA-256", buf);
}

function base64UrlEncode(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 1) {
    s += String.fromCharCode(bytes[i]!);
  }
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function randomString(length = 64): string {
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  let s = "";
  for (let i = 0; i < bytes.length; i += 1) {
    s += String.fromCharCode(bytes[i]!);
  }
  // Treat the string's char codes as a buffer for base64url encoding.
  const arr = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i += 1) arr[i] = s.charCodeAt(i);
  return base64UrlEncode(arr.buffer);
}
