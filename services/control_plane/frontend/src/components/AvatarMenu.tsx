import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  BookOpen,
  ChevronsUpDown,
  LogOut,
  Palette,
  Settings as SettingsIcon,
  User as UserIcon,
  type LucideIcon,
} from "lucide-react";
import type { AuthUser } from "@/stores/auth";
import { api, tokens } from "@/lib/api";
import { signOut } from "@/lib/signOut";
import { useAuth } from "@/stores/auth";
import { useUi } from "@/stores/ui";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { cn } from "@/lib/utils";

/**
 * Avatar + dropdown menu that lives in the top-right of the SPA shell.
 *
 * Replaces the half-built inline avatar button in AppShell
 * (which showed a "?" fallback when no avatar_url was set) with a proper
 * dropdown. Menu items:
 *
 *   View profile         → /profile
 *   Preferences          → /profile#preferences
 *   Account settings     → /configuration
 *   Documentation        → external link
 *   Sign out             → POST /api/auth/logout + clear tokens + redirect
 *
 * Avatar rendering order:
 *   1. user.avatar_url  → <img>
 *   2. first_name OR    → initial letter in brandbook-accent circle
 *      username letter
 *   3. nothing at all   → inline person silhouette SVG (never "?")
 */

interface MenuItem {
  to?: string;
  href?: string;
  icon: LucideIcon;
  label: string;
  destructive?: boolean;
}

const MENU_ITEMS: MenuItem[] = [
  { to: "/profile", icon: UserIcon, label: "View profile" },
  { to: "/profile", icon: Palette, label: "Preferences" },
  { href: "https://docs.fast2.dev", icon: BookOpen, label: "Documentation" },
  { to: "#sign-out", icon: LogOut, label: "Sign out", destructive: true },
];

/** Admin-only menu item — appended at runtime in the render loop below.
 * Keeps the static ``MENU_ITEMS`` array cache-friendly so the menu
 * footer (ThemeSwitcher) doesn't churn on every render. */
const ADMIN_MENU_ITEM: MenuItem = {
  to: "/admin",
  icon: SettingsIcon,
  label: "Administrator panel",
};

function AvatarBubble({ user }: { user: AuthUser | null }) {
  const initial = (
    user?.first_name?.[0] ??
    user?.username?.[0] ??
    ""
  ).toUpperCase();

  if (user?.avatar_url) {
    return (
      <img
        src={user.avatar_url}
        alt=""
        className="h-6 w-6 rounded-full"
      />
    );
  }
  if (initial) {
    return (
      <span
        className="flex h-6 w-6 items-center justify-center rounded-full text-[10px] font-semibold"
        style={{
          backgroundColor: "color-mix(in srgb, var(--accent, #F8832F) 15%, transparent)",
          color: "var(--accent, #F8832F)",
        }}
        aria-hidden
      >
        {initial}
      </span>
    );
  }
  // Brandbook-grey person silhouette — never "?" again.
  return (
    <svg
      viewBox="0 0 24 24"
      width="24"
      height="24"
      aria-hidden
      className="h-6 w-6"
    >
      <circle cx="12" cy="8" r="4" fill="currentColor" opacity="0.7" />
      <path
        d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"
        fill="currentColor"
        opacity="0.45"
      />
    </svg>
  );
}

export function AvatarMenu() {
  const { user, setUser } = useAuth();
  const { authBypass, themePreference, setThemePreference } = useUi();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // Close on click-outside or Escape
  useEffect(() => {
    if (!open) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    function onClick(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onClick);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onClick);
    };
  }, [open]);

  async function handleSignOut() {
    setOpen(false);
    setUser(null);
    await signOut();
  }


  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-label="User menu"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex h-8 items-center gap-2 rounded-md border border-border pl-1 pr-2 text-sm transition-colors hover:bg-muted"
      >
        <AvatarBubble user={user} />
        <span className="hidden sm:inline">
          {user?.first_name || user?.username || "Profile"}
        </span>
        <ChevronsUpDown className="h-3 w-3 text-muted-foreground" />
      </button>

      {open && (
        <div
          role="menu"
          aria-label="User menu"
          className="absolute right-0 top-10 z-40 w-60 rounded-md border border-border bg-popover p-1 shadow-lg"
        >
          <div className="px-3 py-2 text-xs text-muted-foreground">
            Signed in as
            <div className="mt-0.5 truncate text-sm font-medium text-foreground">
              {user?.email || user?.username || "—"}
            </div>
            {authBypass && (
              <div className="mt-1 inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-950 dark:text-amber-100">
                DEV
              </div>
            )}
          </div>
          <div className="my-1 h-px bg-border" />
          {/* Light / Dark / System switcher lives in the avatar
              menu footer so the user can flip the dim without leaving the
              current route. Persisting the choice is handled by App.tsx's
              AuthBootstrap (PATCH /api/profile). */}
          <div
            className="flex items-center justify-between gap-2 px-2 py-1.5"
            data-testid="avatar-theme-switcher"
          >
            <span className="text-xs text-muted-foreground">Theme</span>
            <ThemeSwitcher
              value={themePreference}
              onChange={(p) => {
                setThemePreference(p);
                // Fire-and-forget PATCH so the choice follows the user
                // across browsers. We don't await — the localStorage write
                // in setThemePreference is the source of truth for THIS
                // browser; the server copy is best-effort.
                api.patch("/api/profile", { theme_preference: p }).catch(() => {});
              }}
              compact
            />
          </div>
          <div className="my-1 h-px bg-border" />
          {[...(user?.is_admin ? [ADMIN_MENU_ITEM] : []), ...MENU_ITEMS].map((item, idx) => {
            const Icon = item.icon;
            if (item.to === "#sign-out") {
              return (
                <button
                  key={idx}
                  type="button"
                  role="menuitem"
                  onClick={handleSignOut}
                  className={cn(
                    "flex w-full items-center gap-2 rounded-sm px-3 py-1.5 text-sm",
                    item.destructive
                      ? "text-destructive hover:bg-destructive/10"
                      : "hover:bg-muted",
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {item.label}
                </button>
              );
            }
            if (item.href) {
              return (
                <a
                  key={idx}
                  href={item.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  role="menuitem"
                  className="flex w-full items-center gap-2 rounded-sm px-3 py-1.5 text-sm hover:bg-muted"
                >
                  <Icon className="h-3.5 w-3.5" />
                  {item.label}
                </a>
              );
            }
            return (
              <Link
                key={idx}
                to={item.to!}
                role="menuitem"
                onClick={() => setOpen(false)}
                className="flex w-full items-center gap-2 rounded-sm px-3 py-1.5 text-sm hover:bg-muted"
              >
                <Icon className="h-3.5 w-3.5" />
                {item.label}
              </Link>
            );
          })}
        </div>
      )}
    </div>
  );
}