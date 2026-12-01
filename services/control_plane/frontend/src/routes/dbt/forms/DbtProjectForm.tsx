/**
 * DbtProjectForm — hybrid form for ``dbt_project.yml``.
 *
 * version / profile inputs, ``+meta.owner``, f2dq monitoring flags,
 * ``vars`` KV editor; the dbt internals (paths, clean-targets…) stay
 * collapsed + read-only. All patches are ruamel/comment-preserving.
 */
import { useMemo, useState } from "react";
import { BookUser, FolderTree, Save, Settings2, Variable } from "lucide-react";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, StageBody } from "../api";
import {
  CollapsedInternals,
  FormSection,
  KVEditor,
  SwitchInput,
  TextInput,
} from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

export function DbtProjectForm({ view, canEdit, onSave, saving }: Props) {
  const doc = (view.parsed ?? {}) as Record<string, unknown>;
  const projectName = str(doc.name);
  const models = (doc.models ?? {}) as Record<string, unknown>;
  const modelRoot = (models[projectName] ?? {}) as Record<string, unknown>;

  const [version, setVersion] = useState(() => str(doc.version));
  const [profile, setProfile] = useState(() => str(doc.profile));
  const [owner, setOwner] = useState(() => {
    const meta = (modelRoot["+meta"] ?? {}) as Record<string, unknown>;
    return str(meta.owner);
  });

  // f2dq monitoring groups: models.<project>.<group>.+meta with f2dq keys.
  const groups = useMemo(() => {
    const out: { group: string; monitored: string; timeFilter: string }[] = [];
    for (const [group, node] of Object.entries(modelRoot)) {
      if (!group.startsWith("+") && node && typeof node === "object") {
        const meta = ((node as Record<string, unknown>)["+meta"] ?? {}) as Record<string, unknown>;
        if ("f2dq_monitored" in meta || "f2dq_time_filter" in meta) {
          out.push({
            group,
            monitored: meta.f2dq_monitored ? "true" : "false",
            timeFilter: str(meta.f2dq_time_filter),
          });
        }
      }
    }
    return out;
  }, [modelRoot]);

  const [f2dq, setF2dq] = useState(() =>
    Object.fromEntries(
      groups.map((g) => [g.group, { monitored: g.monitored, timeFilter: g.timeFilter }]),
    ),
  );

  const varsOriginal = useMemo(() => {
    const v = (doc.vars ?? {}) as Record<string, unknown>;
    return Object.fromEntries(Object.entries(v).map(([k, val]) => [k, str(val)]));
  }, [doc]);
  const [vars, setVars] = useState<Record<string, string>>(varsOriginal);

  const dirtyPatches = (): Patch[] => {
    const patches: Patch[] = [];
    if (version !== str(doc.version)) patches.push({ path: ["version"], value: version });
    if (profile !== str(doc.profile)) patches.push({ path: ["profile"], value: profile });
    const meta = (modelRoot["+meta"] ?? {}) as Record<string, unknown>;
    if (owner !== str(meta.owner)) {
      patches.push({ path: ["models", projectName, "+meta", "owner"], value: owner });
    }
    for (const [group, s] of Object.entries(f2dq)) {
      const meta = (((modelRoot[group] ?? {}) as Record<string, unknown>)["+meta"] ??
        {}) as Record<string, unknown>;
      const wasMonitored = meta.f2dq_monitored ? "true" : "false";
      if (s.monitored !== wasMonitored) {
        patches.push({
          path: ["models", projectName, group, "+meta", "f2dq_monitored"],
          value: s.monitored === "true",
        });
      }
      if (s.timeFilter !== str(meta.f2dq_time_filter)) {
        patches.push({
          path: ["models", projectName, group, "+meta", "f2dq_time_filter"],
          value: s.timeFilter,
        });
      }
    }
    for (const [k, v] of Object.entries(vars)) {
      if (v !== varsOriginal[k]) patches.push({ path: ["vars", k], value: v });
    }
    for (const k of Object.keys(varsOriginal)) {
      if (!(k in vars)) patches.push({ path: ["vars", k], value: null });
    }
    return patches;
  };

  const patches = dirtyPatches();
  const internals = Object.fromEntries(
    Object.entries(doc).filter(([k]) =>
      ["name", "target-path", "model-paths", "analysis-paths", "test-paths", "seed-paths", "macro-paths", "snapshot-paths", "clean-targets"].includes(k),
    ),
  );

  return (
    <div className="flex flex-col gap-4">
      <FormSection icon={Settings2} title="Project" help="Identity and dbt profile wiring">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <TextInput label="Project name" value={projectName} onChange={() => {}} disabled help="Rename via the Rename action" />
          <TextInput label="Version" value={version} onChange={setVersion} disabled={!canEdit} mono />
          <TextInput label="Profile" value={profile} onChange={setProfile} disabled={!canEdit} mono help="Must match the profiles.yml root key" />
        </div>
      </FormSection>

      <FormSection icon={BookUser} title="Ownership" help="models → +meta.owner">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <TextInput label="Owner" value={owner} onChange={setOwner} disabled={!canEdit} placeholder="team-or-person" />
        </div>
      </FormSection>

      <FormSection icon={FolderTree} title="f2dq monitoring" help="Per model group (+meta flags)">
        {groups.length === 0 && (
          <p className="text-xs text-muted-foreground">No f2dq flags found under models → {projectName}.</p>
        )}
        <div className="flex flex-col gap-3">
          {groups.map((g) => (
            <div key={g.group} className="rounded-md border border-border/60 bg-muted/10 p-3">
              <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                {g.group}
              </div>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <SwitchInput
                  label="f2dq_monitored"
                  help={`true / false (boolean in file)`}
                  value={f2dq[g.group]?.monitored ?? "false"}
                  trueValue="true"
                  falseValue="false"
                  disabled={!canEdit}
                  onChange={(v) => setF2dq((s) => ({ ...s, [g.group]: { ...s[g.group], monitored: v } }))}
                />
                <TextInput
                  label="f2dq_time_filter"
                  value={f2dq[g.group]?.timeFilter ?? ""}
                  onChange={(v) => setF2dq((s) => ({ ...s, [g.group]: { ...s[g.group], timeFilter: v } }))}
                  disabled={!canEdit}
                  mono
                  placeholder="created_at"
                />
              </div>
            </div>
          ))}
        </div>
      </FormSection>

      <FormSection icon={Variable} title="vars" help="dbt project variables (key → value)">
        <KVEditor
          label="Variables"
          entries={vars}
          onChange={setVars}
          disabled={!canEdit}
          keyPlaceholder="new_var"
          valuePlaceholder="value"
        />
      </FormSection>

      <CollapsedInternals title="Internals (read-only)">
        <pre className="overflow-x-auto rounded-md border border-border/60 bg-muted/20 p-3 font-mono text-xs text-muted-foreground">
          {JSON.stringify(internals, null, 2)}
        </pre>
      </CollapsedInternals>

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
