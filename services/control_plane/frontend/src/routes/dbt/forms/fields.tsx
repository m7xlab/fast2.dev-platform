/**
 * fields — shared form primitives for the dbt config structured editors.
 *
 * Everything here uses the fast2.dev token palette only (bg-card,
 * border-border, text-foreground / text-muted-foreground, Badge tones).
 */
import * as React from "react";
import {
  Bug,
  Camera,
  ChevronDown,
  Database,
  Landmark,
  Plus,
  RefreshCcwDot,
  ShieldCheck,
  Sprout,
  Workflow,
  X,
  type LucideIcon,
} from "lucide-react";
import { Button } from "@/components/Button";
import { cn } from "@/lib/utils";

/* ------------------------------------------------------------------ */
/* human feature labels (shared with the list + detail views)          */
/* ------------------------------------------------------------------ */

export const FEATURE_META: Record<string, { label: string; icon: LucideIcon }> = {
  dbt_source: { label: "DBT Source", icon: Database },
  dbt_seed: { label: "DBT Seed", icon: Sprout },
  dbt_snapshot: { label: "DBT Snapshot", icon: Camera },
  debug: { label: "Debug", icon: Bug },
  airbyte_replication: { label: "Airbyte Replication", icon: RefreshCcwDot },
  governance: { label: "Governance", icon: Landmark },
  data_quality: { label: "Data Quality", icon: ShieldCheck },
  dynamic_dag: { label: "Dynamic DAG", icon: Workflow },
};

export const DAG_FLAG_LABELS: Record<string, string> = {
  DBT_SEED: "DBT Seed",
  DBT_SOURCE: "DBT Source",
  DBT_SNAPSHOT: "DBT Snapshot",
  AIRBYTE_REPLICATION_FLAG: "Airbyte Replication",
};

/* ------------------------------------------------------------------ */
/* layout                                                              */
/* ------------------------------------------------------------------ */

export function FormSection({
  icon: Icon,
  title,
  help,
  right,
  children,
}: {
  icon?: LucideIcon;
  title: string;
  help?: string;
  right?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-lg border border-border bg-card">
      <header className="flex items-center justify-between gap-2 border-b border-border/60 px-4 py-2.5">
        <div className="flex items-center gap-2">
          {Icon && (
            <span className="flex h-7 w-7 items-center justify-center rounded-md bg-primary/10 text-primary">
              <Icon className="h-3.5 w-3.5" />
            </span>
          )}
          <div>
            <h4 className="text-sm font-semibold text-foreground">{title}</h4>
            {help && <p className="text-xs text-muted-foreground">{help}</p>}
          </div>
        </div>
        {right}
      </header>
      <div className="p-4">{children}</div>
    </section>
  );
}

/* ------------------------------------------------------------------ */
/* scalar inputs                                                       */
/* ------------------------------------------------------------------ */

export function TextInput({
  label,
  value,
  onChange,
  disabled,
  mono,
  type = "text",
  placeholder,
  error,
  help,
  className,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
  mono?: boolean;
  type?: string;
  placeholder?: string;
  error?: string | null;
  help?: string;
  className?: string;
}) {
  return (
    <label className={cn("block", className)}>
      <span className="mb-1 block text-xs font-medium text-muted-foreground">{label}</span>
      <input
        type={type}
        value={value}
        disabled={disabled}
        spellCheck={false}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className={cn(
          "w-full rounded-md border bg-card px-2.5 py-1.5 text-sm text-foreground",
          "placeholder:text-muted-foreground/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          mono && "font-mono text-xs",
          error ? "border-destructive" : "border-border",
          disabled && "cursor-default bg-muted/20 text-muted-foreground",
        )}
      />
      {error ? (
        <span className="mt-1 block text-xs text-destructive">{error}</span>
      ) : help ? (
        <span className="mt-1 block text-xs text-muted-foreground">{help}</span>
      ) : null}
    </label>
  );
}

/**
 * Switch for the file's STRING booleans ('True'/'False' round-trip
 * unchanged — never coerced to real booleans).
 */
export function SwitchInput({
  label,
  help,
  value,
  onChange,
  disabled,
  trueValue = "True",
  falseValue = "False",
}: {
  label: string;
  help?: string;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
  trueValue?: string;
  falseValue?: string;
}) {
  const on = value === trueValue;
  return (
    <div className="flex items-center justify-between gap-3 rounded-md border border-border/60 bg-muted/10 px-3 py-2">
      <div className="min-w-0">
        <div className="truncate text-sm text-foreground">{label}</div>
        {help && <div className="text-xs text-muted-foreground">{help}</div>}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        disabled={disabled}
        onClick={() => onChange(on ? falseValue : trueValue)}
        className={cn(
          "relative h-5 w-9 shrink-0 rounded-full border transition-colors",
          on ? "border-success/50 bg-success/30" : "border-border bg-muted",
          disabled && "cursor-default opacity-50",
        )}
      >
        <span
          className={cn(
            "absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all",
            on ? "left-[18px] bg-success" : "left-0.5 bg-muted-foreground",
          )}
        />
      </button>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* list editors                                                        */
/* ------------------------------------------------------------------ */

export function ChipListEditor({
  label,
  values,
  onChange,
  disabled,
  placeholder = "add tag…",
  mono,
  help,
}: {
  label: string;
  values: string[];
  onChange: (v: string[]) => void;
  disabled?: boolean;
  placeholder?: string;
  mono?: boolean;
  help?: string;
}) {
  const [draft, setDraft] = React.useState("");
  const add = () => {
    const v = draft.trim();
    if (!v || values.includes(v)) {
      setDraft("");
      return;
    }
    onChange([...values, v]);
    setDraft("");
  };
  return (
    <div>
      <span className="mb-1 block text-xs font-medium text-muted-foreground">{label}</span>
      <div className="rounded-md border border-border bg-card p-1.5">
        <div className="flex flex-wrap gap-1.5">
          {values.length === 0 && (
            <span className="px-1 py-0.5 text-xs text-muted-foreground">none</span>
          )}
          {values.map((v) => (
            <span
              key={v}
              className={cn(
                "inline-flex items-center gap-1 rounded-full border border-border bg-muted/40 px-2 py-0.5 text-xs text-foreground",
                mono && "font-mono",
              )}
            >
              {v}
              {!disabled && (
                <button
                  type="button"
                  onClick={() => onChange(values.filter((x) => x !== v))}
                  className="text-muted-foreground hover:text-destructive"
                  aria-label={`remove ${v}`}
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </span>
          ))}
        </div>
        {!disabled && (
          <div className="mt-1.5 flex items-center gap-1.5">
            <input
              value={draft}
              placeholder={placeholder}
              spellCheck={false}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  add();
                }
              }}
              className={cn(
                "flex-1 rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                mono && "font-mono",
              )}
            />
            <Button variant="outline" size="sm" onClick={add} disabled={!draft.trim()}>
              <Plus className="h-3 w-3" /> Add
            </Button>
          </div>
        )}
      </div>
      {help && <span className="mt-1 block text-xs text-muted-foreground">{help}</span>}
    </div>
  );
}

export function KVEditor({
  label,
  entries,
  onChange,
  disabled,
  keyPlaceholder = "key",
  valuePlaceholder = "value",
  mono = true,
  help,
}: {
  label: string;
  entries: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
  disabled?: boolean;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  mono?: boolean;
  help?: string;
}) {
  const [newKey, setNewKey] = React.useState("");
  const [newVal, setNewVal] = React.useState("");
  const keys = Object.keys(entries);
  const set = (k: string, v: string) => onChange({ ...entries, [k]: v });
  const drop = (k: string) => {
    const next = { ...entries };
    delete next[k];
    onChange(next);
  };
  return (
    <div>
      <span className="mb-1 block text-xs font-medium text-muted-foreground">{label}</span>
      <div className="flex flex-col gap-1.5 rounded-md border border-border bg-card p-2">
        {keys.length === 0 && (
          <span className="px-1 py-0.5 text-xs text-muted-foreground">no entries</span>
        )}
        {keys.map((k) => (
          <div key={k} className="flex items-center gap-1.5">
            <input
              value={k}
              readOnly
              className={cn(
                "w-2/5 rounded border border-border bg-muted/20 px-2 py-1 text-xs text-muted-foreground",
                mono && "font-mono",
              )}
            />
            <input
              value={entries[k]}
              disabled={disabled}
              spellCheck={false}
              onChange={(e) => set(k, e.target.value)}
              className={cn(
                "flex-1 rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                mono && "font-mono",
              )}
            />
            {!disabled && (
              <Button variant="ghost" size="icon" title="Remove" onClick={() => drop(k)}>
                <X className="h-3.5 w-3.5 text-muted-foreground" />
              </Button>
            )}
          </div>
        ))}
        {!disabled && (
          <div className="flex items-center gap-1.5 border-t border-border/60 pt-1.5">
            <input
              value={newKey}
              placeholder={keyPlaceholder}
              spellCheck={false}
              onChange={(e) => setNewKey(e.target.value)}
              className={cn(
                "w-2/5 rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                mono && "font-mono",
              )}
            />
            <input
              value={newVal}
              placeholder={valuePlaceholder}
              spellCheck={false}
              onChange={(e) => setNewVal(e.target.value)}
              className={cn(
                "flex-1 rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                mono && "font-mono",
              )}
            />
            <Button
              variant="outline"
              size="sm"
              disabled={!newKey.trim()}
              onClick={() => {
                set(newKey.trim(), newVal);
                setNewKey("");
                setNewVal("");
              }}
            >
              <Plus className="h-3 w-3" /> Add
            </Button>
          </div>
        )}
      </div>
      {help && <span className="mt-1 block text-xs text-muted-foreground">{help}</span>}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* row tables (bouncer / packages / yamllint rules)                    */
/* ------------------------------------------------------------------ */

export interface Column {
  key: string;
  label: string;
  mono?: boolean;
  type?: "text" | "number";
  placeholder?: string;
  width?: string;
}

export type Row = Record<string, string>;

export function TableEditor({
  columns,
  rows,
  onChange,
  disabled,
  addRow,
  addLabel = "Add row",
  emptyLabel = "No rows yet.",
}: {
  columns: Column[];
  rows: Row[];
  onChange: (rows: Row[]) => void;
  disabled?: boolean;
  addRow?: Row;
  addLabel?: string;
  emptyLabel?: string;
}) {
  const setCell = (i: number, key: string, v: string) =>
    onChange(rows.map((r, idx) => (idx === i ? { ...r, [key]: v } : r)));
  return (
    <div className="flex flex-col gap-2">
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-border bg-muted/20 text-left text-muted-foreground">
              {columns.map((c) => (
                <th key={c.key} className="px-2.5 py-2 font-medium" style={{ width: c.width }}>
                  {c.label}
                </th>
              ))}
              {!disabled && <th className="w-10 px-2 py-2" />}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td className="px-2.5 py-4 text-center text-muted-foreground" colSpan={columns.length + 1}>
                  {emptyLabel}
                </td>
              </tr>
            )}
            {rows.map((row, i) => (
              <tr key={i} className="border-b border-border/40 last:border-0">
                {columns.map((c) => (
                  <td key={c.key} className="px-2 py-1.5">
                    <input
                      type={c.type === "number" ? "number" : "text"}
                      value={row[c.key] ?? ""}
                      disabled={disabled}
                      spellCheck={false}
                      placeholder={c.placeholder}
                      onChange={(e) => setCell(i, c.key, e.target.value)}
                      className={cn(
                        "w-full rounded border border-border bg-card px-2 py-1 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        c.mono && "font-mono",
                        disabled && "cursor-default bg-muted/20 text-muted-foreground",
                      )}
                    />
                  </td>
                ))}
                {!disabled && (
                  <td className="px-1.5 py-1.5">
                    <Button
                      variant="ghost"
                      size="icon"
                      title="Remove row"
                      onClick={() => onChange(rows.filter((_, idx) => idx !== i))}
                    >
                      <X className="h-3.5 w-3.5 text-muted-foreground" />
                    </Button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!disabled && addRow && (
        <div>
          <Button variant="outline" size="sm" onClick={() => onChange([...rows, { ...addRow }])}>
            <Plus className="h-3.5 w-3.5" /> {addLabel}
          </Button>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* segmented control (tri-state secrets, yamllint rule modes)          */
/* ------------------------------------------------------------------ */

export function Segmented({
  options,
  value,
  onChange,
  disabled,
  tone,
}: {
  options: { value: string; label: string }[];
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
  tone?: (v: string) => string;
}) {
  return (
    <div className="inline-flex rounded-md border border-border">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          disabled={disabled}
          onClick={() => onChange(o.value)}
          className={cn(
            "px-2.5 py-1 text-xs font-medium transition-colors first:rounded-l-md last:rounded-r-md",
            value === o.value
              ? cn("bg-primary/15 text-primary", tone?.(o.value))
              : "text-muted-foreground hover:bg-muted/40",
            disabled && "cursor-default opacity-60",
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* small display helpers                                               */
/* ------------------------------------------------------------------ */

export function CollapsedInternals({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="rounded-lg border border-border bg-card">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5 text-sm text-muted-foreground hover:text-foreground">
        <ChevronDown className="h-3.5 w-3.5" />
        {title}
      </summary>
      <div className="border-t border-border/60 p-4">{children}</div>
    </details>
  );
}

export function humanizeSchedule(expr: string | null | undefined): string {
  const v = (expr ?? "").trim();
  const presets: Record<string, string> = {
    "@once": "Once",
    "@hourly": "Hourly",
    "@daily": "Daily",
    "@weekly": "Weekly",
    "@monthly": "Monthly",
    "@yearly": "Yearly",
  };
  if (presets[v]) return presets[v];
  const m = v.match(/^(\d+)\s+(\d+)\s+\*\s+\*\s+\*$/);
  if (m) return `Daily at ${m[2].padStart(2, "0")}:${m[1].padStart(2, "0")}`;
  const h = v.match(/^\*\s+\/\s*(\d+)\s+\*\s+\*\s+\*$/) || v.match(/^\*\/(\d+)\s+\*\s+\*\s+\*$/);
  if (h) return `Every ${h[1]}h`;
  return v ? "Custom schedule" : "—";
}
