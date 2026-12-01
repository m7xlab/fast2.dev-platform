/**
 * BouncerForm — row editor for ``dbt-bouncer.yml``.
 *
 * ``manifest_checks[]`` add / remove rows (name, coverage %, exclude
 * regex) + the ``dbt_artifacts_dir`` input. Patches are
 * comment-preserving ruamel set-paths.
 */
import { useState } from "react";
import { Save, ShieldCheck } from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, StageBody } from "../api";
import { FormSection, TableEditor, TextInput, type Row } from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

function toRows(doc: Record<string, unknown>): Row[] {
  const checks = Array.isArray(doc.manifest_checks) ? doc.manifest_checks : [];
  return checks.map((c) => {
    const row = (c ?? {}) as Record<string, unknown>;
    return {
      name: String(row.name ?? ""),
      min_model_documentation_coverage_pct: String(
        row.min_model_documentation_coverage_pct ?? "",
      ),
      exclude: String(row.exclude ?? ""),
    };
  });
}

export function BouncerForm({ view, canEdit, onSave, saving }: Props) {
  const doc = (view.parsed ?? {}) as Record<string, unknown>;
  const [artifactsDir, setArtifactsDir] = useState(() => String(doc.dbt_artifacts_dir ?? "target"));
  const [rows, setRows] = useState<Row[]>(() => toRows(doc));

  const buildPatches = (): Patch[] => {
    const patches: Patch[] = [];
    if (artifactsDir !== String(doc.dbt_artifacts_dir ?? "target")) {
      patches.push({ path: ["dbt_artifacts_dir"], value: artifactsDir });
    }
    const original = JSON.stringify(toRows(doc));
    const cleaned = rows
      .filter((r) => r.name.trim())
      .map((r) => {
        const out: Record<string, unknown> = { name: r.name.trim() };
        const pct = r.min_model_documentation_coverage_pct.trim();
        if (pct) out.min_model_documentation_coverage_pct = Number(pct);
        if (r.exclude.trim()) out.exclude = r.exclude.trim();
        return out;
      });
    if (JSON.stringify(rows) !== original) {
      patches.push({ path: ["manifest_checks"], value: cleaned });
    }
    return patches;
  };

  const patches = buildPatches();

  return (
    <div className="flex flex-col gap-4">
      <FormSection icon={ShieldCheck} title="dbt-bouncer" help="Manifest checks run by CI after each dbt run">
        <TextInput
          label="dbt_artifacts_dir"
          value={artifactsDir}
          onChange={setArtifactsDir}
          disabled={!canEdit}
          mono
          className="mb-3 max-w-xs"
        />
        <TableEditor
          columns={[
            { key: "name", label: "Check name", mono: true, width: "38%" },
            {
              key: "min_model_documentation_coverage_pct",
              label: "Coverage %",
              type: "number",
              width: "18%",
            },
            { key: "exclude", label: "Exclude regex", mono: true },
          ]}
          rows={rows}
          onChange={setRows}
          disabled={!canEdit}
          addRow={{ name: "", min_model_documentation_coverage_pct: "", exclude: "^dbt_packages" }}
          addLabel="Add check"
          emptyLabel="No manifest checks defined."
        />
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
