/**
 * PackagesForm — row editor for ``packages.yml`` (dbt dependencies).
 *
 * Each row is either a registry package (``package`` + ``version``) or a
 * git package (``git`` + ``revision``); add / remove rows freely.
 */
import { useState } from "react";
import { Package, Save } from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, StageBody } from "../api";
import { FormSection, TableEditor, type Row } from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

function toRows(doc: Record<string, unknown>): Row[] {
  const list = Array.isArray(doc.packages) ? doc.packages : [];
  return list.map((p) => {
    const row = (p ?? {}) as Record<string, unknown>;
    return {
      package: String(row.package ?? ""),
      version: String(row.version ?? ""),
      git: String(row.git ?? ""),
      revision: String(row.revision ?? ""),
    };
  });
}

export function PackagesForm({ view, canEdit, onSave, saving }: Props) {
  const doc = (view.parsed ?? {}) as Record<string, unknown>;
  const [rows, setRows] = useState<Row[]>(() => toRows(doc));

  const buildPatches = (): Patch[] => {
    const cleaned = rows
      .filter((r) => r.package.trim() || r.git.trim())
      .map((r) => {
        if (r.git.trim()) {
          const out: Record<string, unknown> = { git: r.git.trim() };
          if (r.revision.trim()) out.revision = r.revision.trim();
          return out;
        }
        const out: Record<string, unknown> = { package: r.package.trim() };
        if (r.version.trim()) out.version = r.version.trim();
        return out;
      });
    if (JSON.stringify(rows) === JSON.stringify(toRows(doc))) return [];
    return [{ path: ["packages"], value: cleaned }];
  };

  const patches = buildPatches();

  return (
    <div className="flex flex-col gap-4">
      <FormSection
        icon={Package}
        title="Package dependencies"
        help="Registry packages (package + version) or git packages (git + revision)"
      >
        <TableEditor
          columns={[
            { key: "package", label: "Package", mono: true, width: "30%" },
            { key: "version", label: "Version", mono: true, width: "18%" },
            { key: "git", label: "Git URL", mono: true, width: "34%" },
            { key: "revision", label: "Revision", mono: true },
          ]}
          rows={rows}
          onChange={setRows}
          disabled={!canEdit}
          addRow={{ package: "", version: "", git: "", revision: "" }}
          addLabel="Add package"
          emptyLabel="No packages defined."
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
