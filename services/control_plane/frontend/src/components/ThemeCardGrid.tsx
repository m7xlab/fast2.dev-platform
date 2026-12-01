import { cn } from "@/lib/utils";

/**
 * Tone (brand color) picker.
 *
 * Each card previews ONE brand color tone in BOTH its light and dark
 * dimensions side by side. The user picks a tone (mist / paper / …) and
 * independently flips the dim (Light / Dark / System) via the
 * ``ThemeSwitcher``. The active tone gets a 2px primary border + a small
 * checkmark; the active dim is reflected via the surrounding CSS — the
 * card preview shows the tone's light variants on the left and dark on
 * the right so the user can see both at a glance.
 *
 * Inline styles mirror the values in ``frontend/src/styles/globals.css``
 * so the swatch matches what the user gets when the tone is applied
 * globally.
 */

const TONES: {
  name: string;
  light: { surface: string; surface1: string; text1: string; accent: string };
  dark: { surface: string; surface1: string; text1: string; accent: string };
}[] = [
  { name: "mist",     light: { surface: "#FAFAF9", surface1: "#F2F1EE", text1: "#1C1C1A", accent: "#3F7C5A" }, dark: { surface: "#14161A", surface1: "#23272E", text1: "#E8EAED", accent: "#5BA77B" } },
  { name: "paper",    light: { surface: "#F8F6F0", surface1: "#EFECE3", text1: "#232220", accent: "#6A8A3F" }, dark: { surface: "#1A1714", surface1: "#2A251F", text1: "#E8E0D2", accent: "#A8C28F" } },
  { name: "slate",    light: { surface: "#F4F6F8", surface1: "#E9ECF0", text1: "#1B1F23", accent: "#3F6A8A" }, dark: { surface: "#0F141A", surface1: "#1E2530", text1: "#DCE3EC", accent: "#6A8FBF" } },
  { name: "bone",     light: { surface: "#F3F1EE", surface1: "#E6E3DE", text1: "#2A2825", accent: "#5A6A52" }, dark: { surface: "#161412", surface1: "#252220", text1: "#DCD7CE", accent: "#8AA088" } },
  { name: "sand",     light: { surface: "#F6F1E8", surface1: "#EAE3D3", text1: "#2B261F", accent: "#8A6F3F" }, dark: { surface: "#181410", surface1: "#2A2218", text1: "#E2D6BD", accent: "#C2A06F" } },
  { name: "ink",      light: { surface: "#F2F3F5", surface1: "#E5E7EA", text1: "#16181C", accent: "#3F5C7A" }, dark: { surface: "#14161A", surface1: "#23272E", text1: "#E8EAED", accent: "#5BA77B" } },
  { name: "charcoal", light: { surface: "#F4F4F4", surface1: "#E6E6E6", text1: "#1A1A1A", accent: "#5A7A5A" }, dark: { surface: "#161616", surface1: "#242424", text1: "#E5E5E5", accent: "#7AAE7A" } },
  { name: "midnight", light: { surface: "#EEF1F8", surface1: "#DEE3EF", text1: "#161A28", accent: "#3F5A8A" }, dark: { surface: "#0E1320", surface1: "#1B2438", text1: "#DCE3EF", accent: "#6A8FCF" } },
  { name: "forest",   light: { surface: "#EEF1ED", surface1: "#DEE5DC", text1: "#1A2118", accent: "#3F7C5A" }, dark: { surface: "#0F1410", surface1: "#1F271F", text1: "#DDE6DD", accent: "#6FB27A" } },
  { name: "deep",     light: { surface: "#F2EDE7", surface1: "#E6DCD2", text1: "#1F1815", accent: "#8A5C3A" }, dark: { surface: "#14100E", surface1: "#25201C", text1: "#E8DDD3", accent: "#C28F5A" } },
];

export function ThemeCardGrid({
  active,
  onSelect,
}: {
  active: string;
  onSelect: (theme: string) => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-5">
      {TONES.map((t) => {
        const isActive = t.name === active;
        return (
          <button
            key={t.name}
            type="button"
            onClick={() => onSelect(t.name)}
            className={cn(
              "group relative flex flex-col overflow-hidden rounded-md border text-left transition-all hover:scale-[1.02]",
              isActive
                ? "border-2 border-primary shadow-sm"
                : "border-border hover:border-muted-foreground",
            )}
          >
            {isActive && (
              <span className="absolute -right-1.5 -top-1.5 z-10 flex h-5 w-5 items-center justify-center rounded-full bg-primary text-[10px] text-primary-foreground">
                ✓
              </span>
            )}
            <div className="flex w-full">
              <div
                className="flex h-16 w-1/2 items-center justify-between gap-1 px-2"
                style={{ background: t.light.surface }}
              >
                <div
                  className="h-2 w-4 rounded-full"
                  style={{ background: t.light.text1, opacity: 0.6 }}
                />
                <div
                  className="h-3 w-8 rounded text-[8px] font-medium"
                  style={{
                    background: t.light.accent,
                    color: t.light.surface,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  ●
                </div>
              </div>
              <div
                className="flex h-16 w-1/2 items-center justify-between gap-1 px-2"
                style={{ background: t.dark.surface }}
              >
                <div
                  className="h-2 w-4 rounded-full"
                  style={{ background: t.dark.text1, opacity: 0.6 }}
                />
                <div
                  className="h-3 w-8 rounded text-[8px] font-medium"
                  style={{
                    background: t.dark.accent,
                    color: t.dark.surface,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  ●
                </div>
              </div>
            </div>
            <div
              className="flex w-full items-center justify-between gap-1 px-2 py-1.5 text-[10px]"
              style={{
                background: "var(--muted)",
                color: "var(--muted-foreground)",
              }}
            >
              <span className="truncate font-mono">Aa Bb 01</span>
              <span
                className="h-1.5 w-1.5 rounded-full"
                style={{ background: "var(--primary)" }}
              />
            </div>
            <span className="px-2 py-1.5 text-xs font-medium capitalize text-foreground">
              {t.name}
            </span>
          </button>
        );
      })}
    </div>
  );
}