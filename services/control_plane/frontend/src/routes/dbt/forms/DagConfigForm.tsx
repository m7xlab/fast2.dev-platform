/**
 * DagConfigForm — per-DAG structured editor for
 * ``dynamic_dag_config.yml`` (Airflow DAG generation).
 *
 * One card per DAG with schedule validation (``isValidCron`` from
 * ``components/ScheduleEditor.tsx`` + Airflow ``@preset`` expressions),
 * chip tag editors, switch toggles for the string-boolean flags and
 * add / remove DAG entries.
 */
import { useMemo, useState } from "react";
import { Plus, Save, Trash2, Workflow } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { isValidCron } from "@/components/ScheduleEditor";
import type { ConfigFileView, Patch, StageBody } from "../api";
import {
  ChipListEditor,
  DAG_FLAG_LABELS,
  SwitchInput,
  TextInput,
  humanizeSchedule,
} from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

const PRESETS = ["@once", "@hourly", "@daily", "@weekly", "@monthly", "@yearly"];

export function isScheduleValid(expr: string): boolean {
  const v = expr.trim();
  return PRESETS.includes(v) || isValidCron(v);
}

interface DagState {
  DAG_ID: string;
  DAG_DESCRIPTION: string;
  DAG_SCHEDULE_INTERVAL: string;
  DAG_TAG: string[];
  DBT_TAGS: string[];
  flags: Record<string, string>;
}

const FLAG_KEYS = ["DBT_SEED", "DBT_SOURCE", "DBT_SNAPSHOT", "AIRBYTE_REPLICATION_FLAG"];

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

function list(v: unknown): string[] {
  return Array.isArray(v) ? v.map((x) => str(x)) : str(v) ? [str(v)] : [];
}

function toState(entry: Record<string, unknown>): DagState {
  return {
    DAG_ID: str(entry.DAG_ID),
    DAG_DESCRIPTION: str(entry.DAG_DESCRIPTION),
    DAG_SCHEDULE_INTERVAL: str(entry.DAG_SCHEDULE_INTERVAL),
    DAG_TAG: list(entry.DAG_TAG),
    DBT_TAGS: list(entry.DBT_TAGS),
    flags: Object.fromEntries(FLAG_KEYS.map((k) => [k, str(entry[k])])),
  };
}

export function DagConfigForm({ view, canEdit, onSave, saving }: Props) {
  const dags = useMemo(() => {
    const parsed = (view.parsed || {}) as Record<string, unknown>;
    const raw = (parsed.dags || {}) as Record<string, unknown>;
    return Object.fromEntries(
      Object.entries(raw).map(([key, entry]) => [key, toState(entry as Record<string, unknown>)]),
    );
  }, [view]);

  const [state, setState] = useState<Record<string, DagState>>(dags);
  const [newKey, setNewKey] = useState("");
  const original = dags;

  const setField = (dagKey: string, field: "DAG_ID" | "DAG_DESCRIPTION" | "DAG_SCHEDULE_INTERVAL", value: string) =>
    setState((s) => ({ ...s, [dagKey]: { ...s[dagKey], [field]: value } }));
  const setTags = (dagKey: string, field: "DAG_TAG" | "DBT_TAGS", value: string[]) =>
    setState((s) => ({ ...s, [dagKey]: { ...s[dagKey], [field]: value } }));
  const setFlag = (dagKey: string, flag: string, value: string) =>
    setState((s) => ({ ...s, [dagKey]: { ...s[dagKey], flags: { ...s[dagKey].flags, [flag]: value } } }));

  const dirtyDag = (key: string) =>
    JSON.stringify(state[key]) !== JSON.stringify(original[key]);
  const addedKeys = Object.keys(state).filter((k) => !(k in original));
  const removedKeys = Object.keys(original).filter((k) => !(k in state));
  const dirtyKeys = Object.keys(state).filter(dirtyDag);

  const buildPatches = (): Patch[] => {
    const patches: Patch[] = [];
    for (const key of addedKeys) {
      const now = state[key];
      patches.push({
        path: ["dags", key],
        value: {
          DAG_ID: now.DAG_ID,
          DAG_DESCRIPTION: now.DAG_DESCRIPTION,
          DAG_SCHEDULE_INTERVAL: now.DAG_SCHEDULE_INTERVAL,
          DAG_TAG: now.DAG_TAG,
          DBT_TAGS: now.DBT_TAGS,
          ...Object.fromEntries(FLAG_KEYS.filter((f) => now.flags[f] !== "").map((f) => [f, now.flags[f]])),
        },
      });
    }
    for (const key of removedKeys) {
      patches.push({ path: ["dags", key], value: null });
    }
    for (const key of Object.keys(state).filter((k) => k in original)) {
      const now = state[key];
      const was = original[key];
      if (now.DAG_ID !== was.DAG_ID) patches.push({ path: ["dags", key, "DAG_ID"], value: now.DAG_ID });
      if (now.DAG_DESCRIPTION !== was.DAG_DESCRIPTION)
        patches.push({ path: ["dags", key, "DAG_DESCRIPTION"], value: now.DAG_DESCRIPTION });
      if (now.DAG_SCHEDULE_INTERVAL !== was.DAG_SCHEDULE_INTERVAL)
        patches.push({ path: ["dags", key, "DAG_SCHEDULE_INTERVAL"], value: now.DAG_SCHEDULE_INTERVAL });
      if (JSON.stringify(now.DAG_TAG) !== JSON.stringify(was.DAG_TAG))
        patches.push({ path: ["dags", key, "DAG_TAG"], value: now.DAG_TAG });
      if (JSON.stringify(now.DBT_TAGS) !== JSON.stringify(was.DBT_TAGS))
        patches.push({ path: ["dags", key, "DBT_TAGS"], value: now.DBT_TAGS });
      for (const flag of FLAG_KEYS) {
        if (now.flags[flag] !== was.flags[flag] && now.flags[flag] !== "") {
          patches.push({ path: ["dags", key, flag], value: now.flags[flag] });
        }
      }
    }
    return patches;
  };

  const patches = buildPatches();
  const allSchedulesValid = Object.values(state).every((d) => isScheduleValid(d.DAG_SCHEDULE_INTERVAL));

  return (
    <div className="flex flex-col gap-4">
      {Object.keys(state).length === 0 && (
        <div className="rounded-md border border-border bg-muted/20 px-3 py-6 text-center text-sm text-muted-foreground">
          No DAGs defined in this file — add one below.
        </div>
      )}
      {Object.entries(state).map(([dagKey, dag]) => {
        const scheduleOk = isScheduleValid(dag.DAG_SCHEDULE_INTERVAL);
        return (
          <div key={dagKey} className="rounded-lg border border-border bg-card">
            <header className="flex items-center justify-between gap-2 border-b border-border/60 px-4 py-2.5">
              <div className="flex items-center gap-2">
                <span className="flex h-7 w-7 items-center justify-center rounded-md bg-primary/10 text-primary">
                  <Workflow className="h-3.5 w-3.5" />
                </span>
                <div>
                  <div className="text-sm font-semibold text-foreground">{dag.DAG_ID || dagKey}</div>
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                    <span className="font-mono">dags.{dagKey}</span>
                    <Badge tone="info">{humanizeSchedule(dag.DAG_SCHEDULE_INTERVAL)}</Badge>
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                {dirtyDag(dagKey) && !addedKeys.includes(dagKey) && (
                  <Badge tone="warning">modified</Badge>
                )}
                {addedKeys.includes(dagKey) && <Badge tone="info">new</Badge>}
                {canEdit && (
                  <Button
                    variant="ghost"
                    size="icon"
                    title="Remove DAG"
                    onClick={() =>
                      setState((s) => {
                        const n = { ...s };
                        delete n[dagKey];
                        return n;
                      })
                    }
                  >
                    <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                  </Button>
                )}
              </div>
            </header>

            <div className="p-4">
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <TextInput
                  label="DAG_ID"
                  value={dag.DAG_ID}
                  disabled={!canEdit}
                  onChange={(v) => setField(dagKey, "DAG_ID", v)}
                  mono
                />
                <TextInput
                  label="Schedule"
                  value={dag.DAG_SCHEDULE_INTERVAL}
                  disabled={!canEdit}
                  onChange={(v) => setField(dagKey, "DAG_SCHEDULE_INTERVAL", v)}
                  mono
                  error={scheduleOk ? null : "Must be a 5-field cron or an @preset (e.g. @daily)"}
                  help={humanizeSchedule(dag.DAG_SCHEDULE_INTERVAL)}
                />
                <TextInput
                  label="Description"
                  value={dag.DAG_DESCRIPTION}
                  disabled={!canEdit}
                  onChange={(v) => setField(dagKey, "DAG_DESCRIPTION", v)}
                  className="md:col-span-2"
                />
                <ChipListEditor
                  label="DAG tags"
                  values={dag.DAG_TAG}
                  onChange={(v) => setTags(dagKey, "DAG_TAG", v)}
                  disabled={!canEdit}
                  placeholder="add tag…"
                />
                <ChipListEditor
                  label="dbt tags"
                  values={dag.DBT_TAGS}
                  onChange={(v) => setTags(dagKey, "DBT_TAGS", v)}
                  disabled={!canEdit}
                  placeholder="add tag…"
                />
              </div>

              <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
                {FLAG_KEYS.filter((f) => dag.flags[f] !== "" || addedKeys.includes(dagKey)).map((flag) => (
                  <SwitchInput
                    key={flag}
                    label={DAG_FLAG_LABELS[flag] ?? flag}
                    help={flag}
                    value={dag.flags[flag] === "" ? "False" : dag.flags[flag]}
                    disabled={!canEdit}
                    onChange={(v) => setFlag(dagKey, flag, v)}
                  />
                ))}
              </div>
            </div>

            {dirtyDag(dagKey) && canEdit && (
              <footer className="flex items-center justify-end gap-2 border-t border-border/60 px-4 py-2.5">
                <Button
                  size="sm"
                  onClick={() => void onSave({ patches: buildPatches().filter((p) => p.path[1] === dagKey) })}
                  disabled={saving || !scheduleOk}
                >
                  <Save className="mr-1.5 h-3.5 w-3.5" />
                  {saving ? "Staging…" : "Stage changes"}
                </Button>
              </footer>
            )}
          </div>
        );
      })}

      {canEdit && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border border-dashed bg-muted/10 p-3">
          <input
            value={newKey}
            placeholder="new_dag_key (e.g. bash_operator_<project>_hourly)"
            spellCheck={false}
            onChange={(e) => setNewKey(e.target.value)}
            className="flex-1 min-w-56 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
          <Button
            variant="outline"
            size="sm"
            disabled={!newKey.trim() || newKey.trim() in state}
            onClick={() => {
              const key = newKey.trim();
              setState((s) => ({
                ...s,
                [key]: {
                  DAG_ID: key,
                  DAG_DESCRIPTION: "",
                  DAG_SCHEDULE_INTERVAL: "@daily",
                  DAG_TAG: [],
                  DBT_TAGS: [],
                  flags: Object.fromEntries(FLAG_KEYS.map((f) => [f, "False"])),
                },
              }));
              setNewKey("");
            }}
          >
            <Plus className="h-3.5 w-3.5" /> Add DAG
          </Button>
        </div>
      )}

      {patches.length > 0 && canEdit && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-muted-foreground">
            {dirtyKeys.length + addedKeys.length + removedKeys.length} DAG(s) changed
            {removedKeys.length ? ` · ${removedKeys.length} removed` : ""}
          </span>
          <Button onClick={() => void onSave({ patches })} disabled={saving || !allSchedulesValid}>
            <Save className="mr-1.5 h-3.5 w-3.5" />
            {saving ? "Staging…" : "Stage all changes"}
          </Button>
        </div>
      )}
    </div>
  );
}
