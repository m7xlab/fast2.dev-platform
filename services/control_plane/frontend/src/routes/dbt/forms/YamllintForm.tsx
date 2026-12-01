/**
 * YamllintForm — rules table for ``yamllint-config.yaml``.
 *
 * ``extends`` input + rule rows (rule → enable / disable / custom
 * config map) with add / remove. Rule values round-trip as the exact
 * scalars/maps the file holds.
 */
import { useState } from "react";
import { ListChecks, Plus, Save, X } from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, StageBody } from "../api";
import { FormSection, KVEditor, Segmented, TextInput, type Row } from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

interface RuleState {
  rule: string;
  mode: "enable" | "disable" | "custom";
  config: Record<string, string>;
}

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

function coerce(v: string): string | number {
  return /^-?\d+(\.\d+)?$/.test(v.trim()) ? Number(v.trim()) : v;
}

function toStates(doc: Record<string, unknown>): RuleState[] {
  const rules = (doc.rules ?? {}) as Record<string, unknown>;
  return Object.entries(rules).map(([rule, value]) => {
    if (value && typeof value === "object") {
      return {
        rule,
        mode: "custom" as const,
        config: Object.fromEntries(
          Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, str(v)]),
        ),
      };
    }
    return { rule, mode: str(value) === "enable" ? ("enable" as const) : ("disable" as const), config: {} };
  });
}

function same(a: RuleState[], b: RuleState[]): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function YamllintForm({ view, canEdit, onSave, saving }: Props) {
  const doc = (view.parsed ?? {}) as Record<string, unknown>;
  const [extends_, setExtends] = useState(() => str(doc.extends) || "default");
  const [rules, setRules] = useState<RuleState[]>(() => toStates(doc));
  const [newRule, setNewRule] = useState("");

  const buildPatches = (): Patch[] => {
    const patches: Patch[] = [];
    if (extends_ !== str(doc.extends)) patches.push({ path: ["extends"], value: extends_ });
    const original = toStates(doc);
    if (!same(rules, original)) {
      for (const st of original) {
        const now = rules.find((r) => r.rule === st.rule);
        if (!now) {
          patches.push({ path: ["rules", st.rule], value: null });
          continue;
        }
        const value =
          now.mode === "custom"
            ? Object.fromEntries(Object.entries(now.config).map(([k, v]) => [k, coerce(v)]))
            : now.mode;
        if (JSON.stringify(now) !== JSON.stringify(st)) {
          patches.push({ path: ["rules", st.rule], value });
        }
      }
      for (const st of rules) {
        if (!original.find((r) => r.rule === st.rule)) {
          const value =
            st.mode === "custom"
              ? Object.fromEntries(Object.entries(st.config).map(([k, v]) => [k, coerce(v)]))
              : st.mode;
          patches.push({ path: ["rules", st.rule], value });
        }
      }
    }
    return patches;
  };

  const patches = buildPatches();

  return (
    <div className="flex flex-col gap-4">
      <FormSection icon={ListChecks} title="yamllint rules" help="Rule → level / config rows used by CI validation">
        <TextInput
          label="extends"
          value={extends_}
          onChange={setExtends}
          disabled={!canEdit}
          mono
          className="mb-3 max-w-xs"
        />

        <div className="flex flex-col gap-2">
          {rules.map((st, i) => (
            <div key={st.rule} className="rounded-md border border-border/60 bg-muted/10 p-2.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="w-56 truncate font-mono text-xs text-foreground">{st.rule}</span>
                <Segmented
                  options={[
                    { value: "enable", label: "Enable" },
                    { value: "disable", label: "Disable" },
                    { value: "custom", label: "Custom" },
                  ]}
                  value={st.mode}
                  disabled={!canEdit}
                  onChange={(m) =>
                    setRules((rs) =>
                      rs.map((r, idx) => (idx === i ? { ...r, mode: m as RuleState["mode"] } : r)),
                    )
                  }
                />
                {canEdit && (
                  <Button
                    variant="ghost"
                    size="icon"
                    title="Remove rule"
                    onClick={() => setRules((rs) => rs.filter((_, idx) => idx !== i))}
                  >
                    <X className="h-3.5 w-3.5 text-muted-foreground" />
                  </Button>
                )}
              </div>
              {st.mode === "custom" && (
                <div className="mt-2">
                  <KVEditor
                    label="Rule configuration"
                    entries={st.config}
                    onChange={(cfg) =>
                      setRules((rs) => rs.map((r, idx) => (idx === i ? { ...r, config: cfg } : r)))
                    }
                    disabled={!canEdit}
                    keyPlaceholder="option"
                    valuePlaceholder="value"
                  />
                </div>
              )}
            </div>
          ))}
          {rules.length === 0 && (
            <p className="text-xs text-muted-foreground">No rules defined.</p>
          )}
          {canEdit && (
            <div className="flex items-center gap-2 border-t border-border/60 pt-2">
              <input
                value={newRule}
                placeholder="new-rule-name"
                spellCheck={false}
                onChange={(e) => setNewRule(e.target.value)}
                className="w-56 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
              <Button
                variant="outline"
                size="sm"
                disabled={!newRule.trim() || rules.some((r) => r.rule === newRule.trim())}
                onClick={() => {
                  setRules((rs) => [...rs, { rule: newRule.trim(), mode: "disable", config: {} }]);
                  setNewRule("");
                }}
              >
                <Plus className="h-3.5 w-3.5" /> Add rule
              </Button>
            </div>
          )}
        </div>
      </FormSection>

      {canEdit && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-muted-foreground">
            {patches.length ? `${patches.length} unsaved change(s)` : "No unsaved changes"}
          </span>
          <Button onClick={() => void onSave({ patches })} disabled={!patches.length || saving}>
            <Save className="mr-1.5 h-3.5 w-3.5" />
            {saving ? "Staging…" : "Stage changes"}
          </Button>
        </div>
      )}
    </div>
  );
}
