/**
 * DiffView — unified-diff renderer for the dbt config publish flow.
 *
 * Consumes the ``difflib.unified_diff`` line list the API returns on
 * staged edits (``PUT .../files/{file_id}``) and drafts (``GET .../drafts``).
 */
import { cn } from "@/lib/utils";

interface Props {
  diff: string[];
  /** Compact mode caps the visible hunk height. */
  compact?: boolean;
}

export function DiffView({ diff, compact }: Props) {
  if (!diff.length) {
    return (
      <div className="rounded-md border border-border/60 bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
        No changes
      </div>
    );
  }
  return (
    <div
      className={cn(
        "overflow-auto rounded-md border border-border/60 bg-card font-mono text-xs leading-5",
        compact ? "max-h-64" : "max-h-[480px]",
      )}
    >
      {diff.map((line, i) => {
        const isMeta = line.startsWith("+++") || line.startsWith("---");
        const isHunk = line.startsWith("@@");
        const isAdd = line.startsWith("+") && !isMeta;
        const isDel = line.startsWith("-") && !isMeta;
        return (
          <div
            key={i}
            className={cn(
              "px-3",
              isMeta && "bg-muted/40 text-muted-foreground",
              isHunk && "bg-info/10 text-info",
              isAdd && "bg-success/10 text-success",
              isDel && "bg-destructive/10 text-destructive",
              !isMeta && !isHunk && !isAdd && !isDel && "text-muted-foreground",
            )}
          >
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}
