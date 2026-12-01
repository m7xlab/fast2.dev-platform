import { tokens } from "@/lib/api";

/**
 * Ends the console session, then sends the browser to Keycloak's end-session
 * page so every embedded service is logged out too (front-channel logout).
 */
export async function signOut(): Promise<void> {
  let target = "/login";
  try {
    const res = await fetch("/api/auth/logout", { method: "POST", credentials: "include" });
    if (res.ok) {
      const body = (await res.json()) as { logout_url?: string };
      if (body.logout_url) target = body.logout_url;
    }
  } catch {
    /* network error: still clear local state and go to login */
  }
  tokens.clear();
  window.location.href = target;
}
