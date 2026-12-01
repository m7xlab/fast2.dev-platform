import { useQuery } from "@tanstack/react-query";
import { Loader2, AlertTriangle, GitCompare } from "lucide-react";
import { useParams } from "react-router-dom";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import {
  formatDateRelative,
  formatDateShort,
} from "@/lib/utils";

/**
 * Schema-drift panel for /f2dq/:name.
 *
 * Reads ``/api/f2dq/projects/{name}/monitored``
 * and surfaces the per-row ``schema_changes`` array the engine attaches
 * to every monitored entry, plus any ``schema_changes``-shaped list at
 * the payload root (``schema_changes | drifts | changes``).
 *
 * The row keys mirror the themed renderer at
 * ``app/services/shared/render.py::_schema_change_rows`` and
 * ``_schema_change_table_html``: ``table``, ``column``,
 * ``change_type``, ``data_type``, ``old_data_type``, ``detected_at``,
 * and (when present) ``severity``. We deliberately use these names
 * rather than the ``previous_type``/``current_type`` aliases — those keys don't exist in the engine output. The
 * severity falls back to a computed value derived from ``change_type``
 * (added = info, type_changed = warn, removed = error) when the
 * payload doesn't carry an explicit one.
 *
 * Empty state: "No schema drift detected" themed card.
 */
export function SchemaDriftPanel() {
  const { name = "" } = useParams<{ name: string }>();

  const monitored = useQuery({
    queryKey: ["f2dq-monitored", name],
    queryFn: () =>
      api.get<MonitoredPayload | unknown[]>(
        `/api/f2dq/projects/${encodeURIComponent(name)}/monitored`,
      ),
    enabled: Boolean(name),
  });

  // Live schema changes live in overview.json as ``type: schema_change``
  // rows — monitored.json is only the table config list.
  const overview = useQuery({
    queryKey: ["f2dq-overview-schema-drift", name],
    queryFn: () =>
      api.get<RawOverviewRow[] | Record<string, unknown>>(
        `/api/f2dq/projects/${encodeURIComponent(name)}/overview`,
      ),
    enabled: Boolean(name),
  });

  const events = [
    ...(overview.data ? extractDriftFromOverview(overview.data) : []),
    ...(monitored.data ? extractDriftEvents(monitored.data) : []),
  ];

  if (monitored.isLoading || overview.isLoading) {
    return (
      <Card className="p-6">
        <PanelHeader />
        <div className="mt-4 flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading schema drift…
        </div>
      </Card>
    );
  }

  if (monitored.isError) {
    return (
      <Card className="p-6">
        <PanelHeader />
        <div className="mt-4 flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            Couldn&rsquo;t load <code className="font-mono">monitored.json</code>.
            Run a regen to populate.
          </span>
        </div>
      </Card>
    );
  }

  return (
    <Card className="p-6">
      <PanelHeader
        right={
          events.length > 0 ? (
            <Badge tone="destructive">{events.length} change(s)</Badge>
          ) : (
            <Badge tone="success">no drift</Badge>
          )
        }
      />

      {events.length === 0 ? (
        <div className="mt-4 rounded-md border border-dashed border-border bg-card/40 px-4 py-6 text-center text-xs text-muted-foreground">
          No schema drift detected.
        </div>
      ) : (
        <>
          <p className="mt-3 text-[10px] uppercase tracking-wide text-muted-foreground">
            Showing {Math.min(events.length, 20)} of {events.length} change(s)
          </p>
          <div className="mt-2 overflow-x-auto rounded-md border border-border">
            <table className="w-full text-xs">
              <thead className="bg-muted/40 text-left text-[10px] uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Table</th>
                  <th className="px-3 py-2 font-medium">Column</th>
                  <th className="px-3 py-2 font-medium">Change</th>
                  <th className="px-3 py-2 font-medium">Old type</th>
                  <th className="px-3 py-2 font-medium">New type</th>
                  <th className="px-3 py-2 font-medium">Detected</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border font-mono tabular-nums">
                {events.slice(0, 20).map((ev, idx) => (
                  <tr key={`${ev.table}-${ev.column}-${idx}`} className="hover:bg-muted/30">
                    <td className="px-3 py-2 text-foreground">
                      {ev.table || "—"}
                    </td>
                    <td className="px-3 py-2 text-foreground">
                      {ev.column || "—"}
                    </td>
                    <td className="px-3 py-2">
                      <Badge tone={driftTone(ev.changeType, ev.severity)}>
                        {ev.severity ?? ev.changeType ?? "unknown"}
                      </Badge>
                    </td>
                    <td className="px-3 py-2 text-muted-foreground">
                      {ev.oldType || "—"}
                    </td>
                    <td className="px-3 py-2 text-foreground">
                      {ev.newType || "—"}
                    </td>
                    <td className="px-3 py-2 text-muted-foreground">
                      {ev.detectedAt ? formatDateRelative(ev.detectedAt) : "—"}
                      {ev.detectedAt && (
                        <p className="mt-0.5 text-[10px] text-muted-foreground">
                          {formatDateShort(ev.detectedAt)}
                        </p>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Card>
  );
}

// --- internal helpers --------------------------------------------------------

interface MonitoredPayload {
  monitored?: unknown;
  tables?: unknown;
  monitored_tables?: unknown;
  schema_changes?: unknown;
  drifts?: unknown;
  changes?: unknown;
}

interface DriftEvent {
  table: string;
  column: string;
  changeType: string;
  oldType: string;
  newType: string;
  detectedAt: string | null;
  severity: string | null;
}

function PanelHeader({ right }: { right?: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
        <GitCompare className="h-3.5 w-3.5" />
        <span>Schema drift</span>
      </div>
      {right}
    </div>
  );
}

interface RawOverviewRow {
  type?: string;
  table_name?: string;
  column_name?: string;
  computed_on?: string;
  data?: string | Record<string, unknown>;
}

function parseEmbeddedData(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object") {
    return value as Record<string, unknown>;
  }
  if (typeof value === "string" && value.trim()) {
    try {
      const parsed = JSON.parse(value);
      return parsed && typeof parsed === "object"
        ? (parsed as Record<string, unknown>)
        : {};
    } catch {
      return {};
    }
  }
  return {};
}

function bareTable(fqtn: string): string {
  return fqtn.replace(/`/g, "").split(".").pop() ?? fqtn;
}

/** Pull ``type: schema_change`` rows out of flat overview.json. */
function extractDriftFromOverview(
  payload: RawOverviewRow[] | Record<string, unknown>,
): DriftEvent[] {
  if (!Array.isArray(payload)) return [];
  const out: DriftEvent[] = [];
  for (const raw of payload) {
    if (!raw || raw.type !== "schema_change") continue;
    const data = parseEmbeddedData(raw.data);
    const fqtn = stringOrEmpty(raw.table_name);
    const operation = stringOrEmpty(data.operation) || stringOrEmpty(data.change_type);
    const column =
      stringOrEmpty(raw.column_name) ||
      stringOrEmpty(data.column_name) ||
      stringOrEmpty(data.column);
    out.push({
      table: bareTable(fqtn) || fqtn,
      column,
      changeType: operation,
      oldType: stringOrEmpty(
        data.prev_data_type ?? data.old_data_type ?? data.previous_type,
      ),
      newType: stringOrEmpty(
        data.data_type ?? data.current_type ?? data.new_type,
      ),
      detectedAt:
        stringOrNull(raw.computed_on) ||
        stringOrNull(data.detected_time) ||
        stringOrNull(data.detected_at),
      severity: stringOrNull(data.severity),
    });
  }
  return out;
}

/**
 * Pull drift events out of a ``monitored.json`` payload. The engine
 * attaches a per-row ``schema_changes`` array to every entry; older
 * payloads also exposed top-level ``schema_changes | drifts | changes``
 * aliases. We tolerate both shapes — same duck-typing the renderer
 * applies in ``_schema_change_rows``.
 */
function extractDriftEvents(
  payload: MonitoredPayload | unknown[],
): DriftEvent[] {
  if (!payload) return [];
  const candidates: unknown[] = [];

  // Flat list = monitored tables (may embed schema_changes per row).
  if (Array.isArray(payload)) {
    for (const entry of payload) {
      if (!entry || typeof entry !== "object") continue;
      const nested = (entry as Record<string, unknown>).schema_changes;
      if (Array.isArray(nested)) {
        const table =
          (entry as Record<string, unknown>).table ||
          (entry as Record<string, unknown>).model ||
          (entry as Record<string, unknown>).name ||
          "";
        for (const ev of nested) {
          if (!ev || typeof ev !== "object") continue;
          candidates.push({ table, ...(ev as Record<string, unknown>) });
        }
      }
    }
  } else if (typeof payload === "object") {
    for (const key of ["schema_changes", "drifts", "changes"] as const) {
      const v = payload[key];
      if (Array.isArray(v)) {
        candidates.push(...v);
        break;
      }
    }

    for (const key of ["monitored", "tables", "monitored_tables"] as const) {
      const v = payload[key];
      if (Array.isArray(v)) {
        for (const entry of v) {
          if (!entry || typeof entry !== "object") continue;
          const nested = (entry as Record<string, unknown>).schema_changes;
          if (Array.isArray(nested)) {
            const table =
              (entry as Record<string, unknown>).table ||
              (entry as Record<string, unknown>).name ||
              "";
            for (const ev of nested) {
              if (!ev || typeof ev !== "object") continue;
              candidates.push({ table, ...(ev as Record<string, unknown>) });
            }
          }
        }
        break;
      }
    }
  }

  const out: DriftEvent[] = [];
  for (const raw of candidates) {
    if (!raw || typeof raw !== "object") continue;
    const e = raw as Record<string, unknown>;
    const table = stringOrEmpty(e.table || e.name || e.fqtn || e.model);
    const column = stringOrEmpty(e.column || e.column_name);
    const changeType = stringOrEmpty(e.change_type || e.operation);
    const oldType = stringOrEmpty(
      e.old_data_type ?? e.previous_type ?? e.old_type ?? e.prev_data_type,
    );
    const newType = stringOrEmpty(
      e.data_type ?? e.current_type ?? e.new_type,
    );
    const detectedAt = stringOrNull(e.detected_at || e.detected_time || e.time);
    const severity = stringOrNull(e.severity);
    if (!column && !changeType) continue;
    out.push({
      table,
      column,
      changeType,
      oldType,
      newType,
      detectedAt,
      severity,
    });
  }
  return out;
}

function driftTone(
  changeType: string,
  severity: string | null,
): "info" | "warning" | "destructive" | "success" | "neutral" {
  const sev = (severity ?? "").toLowerCase();
  if (sev === "error" || sev === "high" || sev === "critical") {
    return "destructive";
  }
  if (sev === "warn" || sev === "warning") return "warning";
  const ct = changeType.toLowerCase();
  if (ct === "removed") return "destructive";
  if (ct === "type_changed") return "warning";
  if (ct === "added") return "info";
  return "neutral";
}

function stringOrNull(v: unknown): string | null {
  return typeof v === "string" && v ? v : null;
}

function stringOrEmpty(v: unknown): string {
  return typeof v === "string" ? v : "";
}