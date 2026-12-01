import { Monitor, Moon, Sun } from "lucide-react";
import { cn } from "@/lib/utils";
import type { ThemePreference } from "@/stores/ui";

/**
 * Light / dark / system dim switcher.
 *
 * Three discrete buttons
 * (Light / Dark / System). Lives in the avatar-menu footer on every
 * page (see AvatarMenu.tsx) so the user can flip the dim without
 * leaving the current route.
 *
 * Tone (mist / paper / slate / …) is a separate axis — it's picked
 * on /profile via ``ThemeCardGrid``. Splitting the two axes was the
 * brief: tone controls the brand palette, the dim switcher controls
 * the OS-style light/dark override.
 */
const OPTIONS: {
  value: ThemePreference;
  label: string;
  Icon: typeof Sun;
}[] = [
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "system", label: "System", Icon: Monitor },
];

export function ThemeSwitcher({
  value,
  onChange,
  compact = false,
}: {
  value: ThemePreference;
  onChange: (next: ThemePreference) => void;
  /** Compact = single-row pill (used in the avatar menu footer). */
  compact?: boolean;
}) {
  return (
    <div
      role="radiogroup"
      aria-label="Theme mode"
      className={cn(
        "inline-flex items-center gap-1 rounded-md border border-border bg-muted/30 p-1",
        compact ? "text-xs" : "text-sm",
      )}
    >
      {OPTIONS.map(({ value: opt, label, Icon }) => {
        const active = value === opt;
        return (
          <button
            key={opt}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(opt)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-sm px-2.5 py-1 font-medium transition-colors",
              active
                ? "bg-background text-foreground shadow-sm"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <Icon className="h-3.5 w-3.5" />
            {!compact && <span>{label}</span>}
            {compact && <span className="sr-only">{label}</span>}
          </button>
        );
      })}
    </div>
  );
}
