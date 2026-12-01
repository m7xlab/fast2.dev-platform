import { Card, CardContent } from "@/components/Card";
import { ThemeCardGrid } from "@/components/ThemeCardGrid";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { SectionHeader } from "@/components/SectionHeader";
import { useUi } from "@/stores/ui";
import { api } from "@/lib/api";

/**
 * /configuration — "Account settings".
 *
 * Hosts both axes of the new theme system:
 *  - dim: Light / Dark / System (independent OS preference)
 *  - tone: brandbook palette (mist / paper / …)
 *  - a Keycloak profile-link card so users know how to change their
 *    username / email / password (those fields are managed upstream)
 */
export function Configuration() {
  const { tone, setTone, themePreference, setThemePreference } = useUi();

  return (
    <div className="mx-auto max-w-2xl space-y-6 p-6">
      <header>
        <h1 className="text-xl font-semibold tracking-tight">
          Account settings
        </h1>
        <p className="text-sm text-muted-foreground">
          Personal preferences for this console.
        </p>
      </header>

      <Card>
        <SectionHeader
          title="Theme mode"
          description={
            <>
              Light or Dark appearance. Pick <em>System</em> to follow the OS
              preference.
            </>
          }
        />
        <CardContent className="px-6 pb-6">
          <ThemeSwitcher
            value={themePreference}
            onChange={(p) => {
              setThemePreference(p);
              api
                .patch("/api/profile", { theme_preference: p })
                .catch(() => {});
            }}
          />
        </CardContent>
      </Card>

      <Card>
        <SectionHeader
          title="Color tone"
          description={
            <>Independent of light/dark — pick the brand palette you prefer.</>
          }
        />
        <CardContent className="px-6 pb-6">
          <ThemeCardGrid
            active={tone}
            onSelect={(t) => {
              setTone(t);
              api.patch("/api/profile", { tone: t }).catch(() => {});
            }}
          />
        </CardContent>
      </Card>

      <Card>
        <SectionHeader title="Identity is managed upstream" />
        <CardContent className="px-6 pb-6 space-y-2 text-sm">
          <p className="text-muted-foreground">
            Username, email, password, and Keycloak-issued profile picture are
            managed in Keycloak. To change them, open your account page there.
          </p>
          <a
            href="https://auth.fast2.dev/realms/fast2/account"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1.5 rounded-md border border-border px-3 py-1.5 text-sm hover:bg-muted"
          >
            Open Keycloak account →
          </a>
        </CardContent>
      </Card>
    </div>
  );
}
