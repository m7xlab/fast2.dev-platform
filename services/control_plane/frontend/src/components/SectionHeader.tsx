import * as React from "react";
import { cn } from "@/lib/utils";

type StatusTone = "success" | "warning" | "destructive" | "neutral";

const dotTones: Record<StatusTone, string> = {
  success: "bg-success",
  warning: "bg-warning",
  destructive: "bg-destructive",
  neutral: "bg-muted-foreground/50",
};

/** Quiet status marker: a small coloured dot followed by plain text. */
export function StatusDot({
  tone = "neutral",
  className,
  children,
}: {
  tone?: StatusTone;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs font-medium text-muted-foreground",
        className,
      )}
    >
      <span
        aria-hidden
        className={cn("h-1.5 w-1.5 rounded-full", dotTones[tone])}
      />
      {children}
    </span>
  );
}

/**
 * Header for a settings-style card: a title on its own line with a muted
 * sentence underneath. ``CardHeader``/``CardDescription`` are tuned for KPI
 * tiles (label beside a large number) and must not carry sentences.
 */
export function SectionHeader({
  title,
  description,
  status,
  action,
  className,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  status?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex items-start justify-between gap-4 p-6 pb-4",
        className,
      )}
    >
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h3 className="text-base font-semibold tracking-tight text-foreground">
            {title}
          </h3>
          {status}
        </div>
        {description ? (
          <p className="mt-1.5 max-w-prose text-sm font-normal leading-relaxed text-muted-foreground">
            {description}
          </p>
        ) : null}
      </div>
      {action ? <div className="shrink-0">{action}</div> : null}
    </div>
  );
}
