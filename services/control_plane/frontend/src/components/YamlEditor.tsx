/**
 * YamlEditor — the "Advanced" raw-YAML toggle's editing surface.
 *
 * A plain monospace textarea on the design-system tokens (no new hex
 * codes, no editor dependency). The dirty state lives in the caller so
 * Form ⇄ Raw toggles can hand content back and forth.
 */
import { cn } from "@/lib/utils";

interface Props {
  value: string;
  onChange?: (next: string) => void;
  readOnly?: boolean;
  /** Shown when the content has masked credential placeholders. */
  maskedNote?: boolean;
  className?: string;
}

export function YamlEditor({ value, onChange, readOnly, maskedNote, className }: Props) {
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {maskedNote && (
        <div className="flex items-center gap-2 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          Credential values are masked and read-only in this release — only
          non-secret fields can be edited (structured editor coming in Phase 2).
        </div>
      )}
      <textarea
        value={value}
        readOnly={readOnly}
        spellCheck={false}
        onChange={(e) => onChange?.(e.target.value)}
        className={cn(
          "min-h-[420px] w-full resize-y rounded-md border border-border bg-card px-3 py-2",
          "font-mono text-xs leading-5 text-foreground",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          readOnly && "cursor-default bg-muted/20 text-muted-foreground",
        )}
      />
    </div>
  );
}
