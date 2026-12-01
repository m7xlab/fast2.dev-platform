import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "@/stores/auth";
import { tokens } from "@/lib/api";
import { useUi } from "@/stores/ui";

export function AuthGate({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const hasToken = Boolean(tokens.access);
  // When the backend has DISABLE_AUTH_FOR_DEV=true, ``user`` is
  // synthesised by AuthBootstrap even without a token. We wait for
  // ``authResolved`` so the bypass flag is read before any redirect
  // decision is made.
  const { user } = useAuth();
  const { authBypass, authResolved } = useUi();

  if (!authResolved) {
    // Block render until AuthBootstrap has consulted /api/configuration.
    return (
      <div className="flex h-screen items-center justify-center text-sm text-muted-foreground">
        Loading…
      </div>
    );
  }
  if (!user && !hasToken && !authBypass) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <>{children}</>;
}

export function useHasGroup(group: string): boolean {
  const { hasGroup, user } = useAuth();
  return Boolean(user) && hasGroup(group);
}
