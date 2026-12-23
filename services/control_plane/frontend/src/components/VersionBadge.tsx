import { Link } from "react-router-dom";
import { ArrowUpCircle, ShieldAlert } from "lucide-react";
import { cn } from "@/lib/utils";
import { NEEDS_UPGRADE, usePlatformVersion } from "@/lib/platformVersion";

const STYLE = {
  update: "border-border bg-muted/40 text-foreground hover:bg-muted",
  outdated: "border-warning/40 bg-warning/10 text-warning hover:bg-warning/15",
  security: "border-destructive/40 bg-destructive/10 text-destructive hover:bg-destructive/15",
} as const;

export function VersionBadge({ isAdmin }: { isAdmin: boolean }) {
  const { data } = usePlatformVersion(isAdmin);
  if (!isAdmin || !data || !NEEDS_UPGRADE.includes(data.level)) return null;
  const level = data.level as keyof typeof STYLE;
  const Icon = level === "security" ? ShieldAlert : ArrowUpCircle;
  const label = level === "security" ? "Security update available" : "Update available";
  return (
    <Link
      to="/admin/platform-version"
      title={`Running ${data.installed}, latest ${data.latest}`}
      className={cn(
        "flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors",
        STYLE[level],
      )}
    >
      <Icon className="h-3.5 w-3.5" />
      <span>{label}</span>
      <span className="text-muted-foreground">v{data.latest}</span>
    </Link>
  );
}
