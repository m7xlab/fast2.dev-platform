/**
 * SqlfluffForm — INI mini-form for ``.sqlfluff``.
 *
 * Core ``[sqlfluff]`` settings + ``exclude_rules`` chip multi-select +
 * per-rule ``[sqlfluff:rules:*]`` KV sections. The form emits the full
 * raw file text (INI is edited as text — no YAML round-trip).
 */
import { useMemo, useState } from "react";
import { Braces, Save } from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, StageBody } from "../api";
import { ChipListEditor, FormSection, KVEditor, TextInput } from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

interface Section {
  name: string;
  entries: Record<string, string>;
}

function parseIni(raw: string): Section[] {
  const sections: Section[] = [];
  let current: Section | null = null;
  for (const line of raw.split(/\r?\n/)) {
    const m = line.match(/^\s*\[([^\]]+)\]\s*$/);
    if (m) {
      current = { name: m[1], entries: {} };
      sections.push(current);
      continue;
    }
    const kv = line.match(/^\s*([^#;=][^=]*?)\s*=\s*(.*?)\s*$/);
    if (kv && current) {
      current.entries[kv[1].trim()] = kv[2];
    }
  }
  return sections;
}

function renderIni(sections: Section[]): string {
  return (
    sections
      .map((s) => [`[${s.name}]`, ...Object.entries(s.entries).map(([k, v]) => `${k} = ${v}`)].join("\n"))
      .join("\n\n") + "\n"
  );
}

const CORE_KEYS = ["dialect", "templater", "max_line_length", "runaway_limit", "sql_file_exts"];

export function SqlfluffForm({ view, canEdit, onSave, saving }: Props) {
  const [sections, setSections] = useState<Section[]>(() => {
    const parsed = parseIni(view.raw ?? "");
    return parsed.some((s) => s.name === "sqlfluff")
      ? parsed
      : [{ name: "sqlfluff", entries: {} }, ...parsed];
  });

  const core = sections.find((s) => s.name === "sqlfluff") ?? { name: "sqlfluff", entries: {} };
  const ruleSections = sections.filter((s) => s.name !== "sqlfluff");

  const coreKnown = Object.fromEntries(CORE_KEYS.map((k) => [k, core.entries[k] ?? ""]));
  const coreRest = Object.fromEntries(
    Object.entries(core.entries).filter(([k]) => !CORE_KEYS.includes(k) && k !== "exclude_rules"),
  );
  const excludeRules = (core.entries.exclude_rules ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  const setCoreParts = (parts: {
    known?: Record<string, string>;
    rest?: Record<string, string>;
    exclude?: string[];
  }) => {
    const known = parts.known ?? coreKnown;
    const rest = parts.rest ?? coreRest;
    const exclude = parts.exclude ?? excludeRules;
    const entries: Record<string, string> = {};
    for (const [k, v] of Object.entries({ ...known, ...rest })) {
      if (v !== "") entries[k] = v;
    }
    if (exclude.length) entries.exclude_rules = exclude.join(", ");
    setSections((ss) => ss.map((s) => (s.name === "sqlfluff" ? { ...s, entries } : s)));
  };

  const text = renderIni(sections);
  const original = useMemo(() => renderIni(parseIni(view.raw ?? "")), [view.raw]);
  const dirty = text !== original;

  return (
    <div className="flex flex-col gap-4">
      <FormSection icon={Braces} title="SQL lint (dbtf lint) — core" help="[sqlfluff] section of .sqlfluff; dbtf lint reads it and supports the dbt templater only">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {Object.entries(coreKnown).map(([k, v]) => (
            <TextInput
              key={k}
              label={k}
              value={v}
              onChange={(nv) => setCoreParts({ known: { ...coreKnown, [k]: nv } })}
              disabled={!canEdit}
              mono
            />
          ))}
        </div>
        <div className="mt-4">
          <ChipListEditor
            label="exclude_rules"
            values={excludeRules}
            onChange={(exclude) => setCoreParts({ exclude })}
            disabled={!canEdit}
            placeholder="L010"
            mono
            help="Rules excluded from linting (comma-separated in the file)"
          />
        </div>
        <div className="mt-4">
          <KVEditor
            label="Other core settings"
            entries={coreRest}
            onChange={(rest) => setCoreParts({ rest })}
            disabled={!canEdit}
            keyPlaceholder="setting"
            valuePlaceholder="value"
          />
        </div>
      </FormSection>

      {ruleSections.map((s) => (
        <FormSection key={s.name} title={`[${s.name}]`} help="Per-rule settings">
          <KVEditor
            label="Settings"
            entries={s.entries}
            onChange={(entries) =>
              setSections((ss) => ss.map((x) => (x.name === s.name ? { ...x, entries } : x)))
            }
            disabled={!canEdit}
            keyPlaceholder="option"
            valuePlaceholder="value"
          />
        </FormSection>
      ))}

      {canEdit && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-muted-foreground">
            {dirty ? "Unsaved changes" : "No unsaved changes"}
            {ruleSections.length > 0 ? ` · ${ruleSections.length} rule section(s)` : ""}
          </span>
          <Button onClick={() => void onSave({ raw: text })} disabled={!dirty || saving}>
            <Save className="mr-1.5 h-3.5 w-3.5" />
            {saving ? "Staging…" : "Stage changes"}
          </Button>
        </div>
      )}
    </div>
  );
}
