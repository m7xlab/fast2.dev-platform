import { LoadingFrame } from "@/components/LoadingFrame";
import { RefreshCw, ShieldAlert } from "lucide-react";
import { Button } from "@/components/Button";
import { useAuth } from "@/stores/auth";
import { Navigate } from "react-router-dom";

/**
 * Vault iframe page (matches legacy ``data-platform-ui-core``).
 *
 * The legacy console's admin-panel HTML renders its embedded apps with a
 * bare ``<iframe src="…" allow="clipboard-read; clipboard-write">`` — no
 * ``sandbox`` attribute. That is what makes the remote apps work: Vault's
 * OIDC handshake opens nested iframes that pop the OIDC sign-in dialog,
 * and Keycloak's admin console relies on a search-engine worker that
 * needs the parent context to be same-origin. Adding
 * ``sandbox="allow-scripts allow-same-origin …"`` sounds safer but
 * actually creates a double-sandbox where Chrome logs the
 * sandbox-escape warning and the remote apps lose their nested-iframe
 * escape hatch — the same apps that worked for years in the legacy
 * UI start throwing ``Search engine null is not supported`` and HTTP/2
 * stream errors as soon as we wrapped them in a ``sandbox`` token.
 *
 * So we mirror the legacy setup: bare iframe, only the ``allow`` token
 * that we actually need (clipboard). The browser doesn't get the
 * ``sandbox`` cookie jar isolation, but the embed URL is also one we
 * trust — it's either the local ``/api/vault-proxy/...`` reverse
 * proxy (same-origin) or an admin we'd have to give OIDC credentials
 * to anyway.
 */
export function VaultPage() {
  const { user } = useAuth();

  // Defence in depth — the backend already enforces admin via
  // ``require_admin`` on /api/vault-proxy/*. Without this guard a
  // non-admin who somehow navigates here would see an opaque 403.
  if (user && !user.is_admin) {
    return (
      <div className="flex h-[83vh] flex-col items-center justify-center gap-3 p-12 text-center">
        <ShieldAlert className="h-8 w-8 text-muted-foreground" />
        <h2 className="text-base font-medium">Administrator only</h2>
        <p className="max-w-md text-sm text-muted-foreground">
          The Vault UI is restricted to platform administrators. Ask a
          workspace admin to grant you access.
        </p>
        <Button asChild variant="outline" size="sm">
          <a href="/">Back to home</a>
        </Button>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col">
      <div className="flex shrink-0 items-center justify-between border-b border-border bg-muted/30 px-4 py-1.5 text-xs text-muted-foreground">
        <span>
          Vault is served via the in-cluster <code>/ui</code> +{" "}
          <code>/v1</code> reverse proxy (admin-gated). Same-origin OIDC
          cookies are reused — no separate Vault hostname.
        </span>
        <a href="/admin/vault" className="hover:text-foreground">
          Open in admin panel →
        </a>
      </div>
      <LoadingFrame
        title="Vault"
        src="/ui/vault/auth?with=oidc"
        allow="clipboard-read; clipboard-write"
        referrerPolicy="no-referrer"
      />
    </div>
  );
}

/** Tiny placeholder so callers can reference the module without an extra import. */
export function VaultNotAuthorised() {
  return <Navigate to="/" replace />;
}

/** Render sentinel for ``<RefreshCw />`` so Vite tree-shakes it; intentionally
 * imported only on the loading path. */
export const _VaultLoading = () => (
  <div className="flex h-[83vh] items-center justify-center">
    <RefreshCw className="h-5 w-5 animate-spin text-muted-foreground" />
  </div>
);