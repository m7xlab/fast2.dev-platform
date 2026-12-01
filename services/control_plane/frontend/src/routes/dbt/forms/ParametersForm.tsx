/**
 * ParametersForm — the flagship structured editor for
 * ``dbt_airflow_variables.yml`` (Airflow DAG variables).
 *
 * Grouped Identity / Scheduling / Integrations / Features / Advanced-KV
 * with icons, switch toggles for the 'True'/'False' string booleans and
 * chip editors for tag lists. The string booleans round-trip UNCHANGED
 * (never coerced to real booleans, which would rewrite the file).
 */
import { useMemo, useState } from "react";
import {
  CalendarClock,
  Cog,
  Link2,
  Plus,
  Save,
  Tags,
  Trash2,
  Workflow,
} from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, StageBody } from "../api";
import { ChipListEditor, FormSection, SwitchInput, TextInput } from "./fields";

export type { Patch };

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

const TEXT_GROUPS: {
  title: string;
  help: string;
  icon: typeof Workflow;
  keys: string[];
}[] = [
  {
    title: "Identity",
    help: "Project identity and repository wiring",
    icon: Workflow,
    keys: [
      "DBT_PROJECT_NAME",
      "DBT_PROJECT_DIRECTORY",
      "DBT_PROJECT_SOURCE_DIRECTORY",
      "DAG_ID",
      "DAG_OWNER",
      "PROJECT_LEVEL",
      "GIT_URL",
      "GIT_BRANCH",
    ],
  },
  {
    title: "Scheduling",
    help: "When and how the Airflow DAG runs",
    icon: CalendarClock,
    keys: [
      "DAG_SCHEDULE_INTERVAL",
      "DAG_START_DATE",
      "DAG_RETRIES",
      "DAG_RETRY_DELAY_MIN",
      "DAG_MAX_ACTIVE_TASKS",
    ],
  },
  {
    title: "Integrations",
    help: "Airbyte, warehouse and platform targets",
    icon: Link2,
    keys: [
      "AIRBYTE_WORKSPACE_ID",
      "AIRBYTE_CONNECTION_ID",
      "DATA_WAREHOUSE_PLATFORM",
      "PROJECT_ID",
      "DATASET",
      "DATASET_LOCATION",
      "PLATFORM",
      "NAMESPACE",
      "OPERATOR",
    ],
  },
];

const FEATURE_KEYS = [
  "MODEL_DEBUG_LOG",
  "DBT_SEED",
  "DBT_SOURCE",
  "DBT_SNAPSHOT",
  "DEBUG",
  "DBT_DOCS",
  "DBT_BOUNCER",
  "DATA_QUALITY",
  "AIRBYTE_REPLICATION_FLAG",
  "DBT_TAG_ANCESTORS",
  "DBT_TAG_DESENDANTS",
  "F2DC_ENABLE",
  "F2DC_SCHEDULE",
  "DBT_F2DQ_TABLE_SAMPLES",
  "F2DQ_SAVE_TEST_HISTORY",
];

const FEATURE_LABEL: Record<string, string> = {
  MODEL_DEBUG_LOG: "Model debug log",
  DBT_SEED: "DBT Seed",
  DBT_SOURCE: "DBT Source",
  DBT_SNAPSHOT: "DBT Snapshot",
  DEBUG: "Debug",
  DBT_DOCS: "DBT Docs",
  DBT_BOUNCER: "DBT Bouncer",
  DATA_QUALITY: "Data Quality",
  AIRBYTE_REPLICATION_FLAG: "Airbyte Replication",
  DBT_TAG_ANCESTORS: "DBT tag ancestors",
  DBT_TAG_DESENDANTS: "DBT tag descendants",
  F2DC_ENABLE: "F2DC enabled",
  F2DC_SCHEDULE: "F2DC scheduled",
  DBT_F2DQ_TABLE_SAMPLES: "F2DQ table samples",
  F2DQ_SAVE_TEST_HISTORY: "F2DQ test history",
};

/** Tag-like keys edited with chip lists instead of free text. */
const TAG_KEYS = ["DAG_TAG", "DBT_TAGS"];

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

function list(v: unknown): string[] {
  return Array.isArray(v) ? v.map((x) => str(x)) : str(v) ? str(v).split(",").map((s) => s.trim()).filter(Boolean) : [];
}

export function ParametersForm({ view, canEdit, onSave, saving }: Props) {
  const parsed = (view.parsed || {}) as Record<string, unknown>;
  const rootKey = useMemo(() => Object.keys(parsed)[0] || "", [parsed]);
  const params = useMemo(
    () =>
      rootKey && typeof parsed[rootKey] === "object" && parsed[rootKey] !== null
        ? (parsed[rootKey] as Record<string, unknown>)
        : {},
    [parsed, rootKey],
  );

  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(Object.entries(params).map(([k, v]) => [k, str(v)])),
  );
  const [tags, setTags] = useState<Record<string, string[]>>(() =>
    Object.fromEntries(
      TAG_KEYS.filter((k) => k in params).map((k) => [k, list(params[k])]),
    ),
  );
  const [newKey, setNewKey] = useState("");
  const [newVal, setNewVal] = useState("");

  const grouped = new Set([
    ...TEXT_GROUPS.flatMap((g) => g.keys),
    ...FEATURE_KEYS,
    ...TAG_KEYS,
  ]);
  const advanced = Object.keys(values).filter((k) => !grouped.has(k) && !(k in tags));

  const set = (key: string, v: string) => setValues((s) => ({ ...s, [key]: v }));
  const removed = Object.keys(params).filter((k) => !(k in values) && !(k in tags));
  const dirty = Object.keys(values).filter(
    (k) => !(k in tags) && values[k] !== str(params[k]),
  );
  const dirtyTags = Object.keys(tags).filter(
    (k) => JSON.stringify(tags[k]) !== JSON.stringify(list(params[k])),
  );

  const save = () => {
    const patches: Patch[] = [
      ...dirty.map((k) => ({ path: [rootKey, k], value: values[k] })),
      // Tag lists round-trip as YAML arrays.
      ...dirtyTags.map((k) => ({ path: [rootKey, k], value: tags[k] })),
      // Removals are modelled as null values; the server drops the key.
      ...removed.map((k) => ({ path: [rootKey, k], value: null })),
    ];
    void onSave({ patches });
  };

  const changeCount = dirty.length + dirtyTags.length + removed.length;

  return (
    <div className="flex flex-col gap-4">
      {!rootKey && (
        <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          Could not detect the Airflow variable name (root key) in this file.
        </div>
      )}

      {TEXT_GROUPS.map((group) => (
        <FormSection key={group.title} icon={group.icon} title={group.title} help={group.help}>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {group.keys
              .filter((k) => k in values && !(k in tags))
              .map((k) => (
                <TextInput
                  key={k}
                  label={k}
                  value={values[k] ?? ""}
                  disabled={!canEdit}
                  onChange={(v) => set(k, v)}
                  mono
                />
              ))}
          </div>
        </FormSection>
      ))}

      <FormSection
        icon={Tags}
        title="Tag lists"
        help="Stored as YAML arrays — click ✕ to remove, type + Enter to add"
      >
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {TAG_KEYS.filter((k) => k in params).map((k) => (
            <ChipListEditor
              key={k}
              label={k === "DBT_TAGS" ? "DBT_TAGS — dbt tags" : "DAG_TAG — DAG tags"}
              values={tags[k] ?? []}
              onChange={(v) => setTags((s) => ({ ...s, [k]: v }))}
              disabled={!canEdit}
              placeholder="add…"
            />
          ))}
        </div>
      </FormSection>

      <FormSection
        icon={Cog}
        title="Features"
        help="String booleans — 'True' / 'False' are stored exactly as shown"
      >
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {FEATURE_KEYS.filter((k) => k in values).map((k) => (
            <SwitchInput
              key={k}
              label={FEATURE_LABEL[k] || k}
              help={k}
              value={values[k] ?? ""}
              disabled={!canEdit}
              onChange={(v) => set(k, v)}
            />
          ))}
        </div>
      </FormSection>

      <FormSection title="Advanced parameters" help="Any parameter without a dedicated field">
        <div className="flex flex-col gap-2">
          {advanced.map((k) => (
            <div key={k} className="flex items-center gap-2">
              <input
                value={k}
                readOnly
                className="w-1/3 rounded-md border border-border bg-muted/20 px-2.5 py-1.5 font-mono text-xs text-muted-foreground"
              />
              <input
                value={values[k] ?? ""}
                disabled={!canEdit}
                spellCheck={false}
                onChange={(e) => set(k, e.target.value)}
                className="flex-1 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
              {canEdit && (
                <Button
                  variant="ghost"
                  size="icon"
                  title="Remove parameter"
                  onClick={() =>
                    setValues((s) => {
                      const n = { ...s };
                      delete n[k];
                      return n;
                    })
                  }
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              )}
            </div>
          ))}
          {canEdit && (
            <div className="flex items-center gap-2 border-t border-border/60 pt-2">
              <input
                value={newKey}
                placeholder="NEW_PARAMETER"
                spellCheck={false}
                onChange={(e) => setNewKey(e.target.value)}
                className="w-1/3 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground"
              />
              <input
                value={newVal}
                placeholder="value"
                spellCheck={false}
                onChange={(e) => setNewVal(e.target.value)}
                className="flex-1 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground"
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
                <Plus className="h-3.5 w-3.5" /> Add
              </Button>
            </div>
          )}
        </div>
      </FormSection>

      {canEdit && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-muted-foreground">
            {changeCount ? `${changeCount} unsaved change(s)` : "No unsaved changes"}
          </span>
          <Button onClick={save} disabled={!changeCount || saving}>
            <Save className="mr-1.5 h-3.5 w-3.5" />
            {saving ? "Staging…" : "Stage changes"}
          </Button>
        </div>
      )}
    </div>
  );
}
