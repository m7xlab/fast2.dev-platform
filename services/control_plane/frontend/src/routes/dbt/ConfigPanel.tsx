/**
 * ConfigPanel — the Configuration tab: the 8-file rail + per-file
 * Form ⇄ Advanced (raw YAML) editors with staging, validation and the
 * publish flow.
 *
 * Form mode is the DEFAULT for every file (Phase 2 — structured editors
 * for all 8); Advanced keeps the raw YamlEditor behind an explicit pill.
 */
import { useEffect, useState } from "react";
import {
  Braces,
  CheckCircle2,
  FileCode2,
  Gauge,
  KeyRound,
  Layers3,
  ListChecks,
  Loader2,
  Lock,
  Package,
  Pencil,
  Send,
  Settings2,
  ShieldCheck,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { YamlEditor } from "@/components/YamlEditor";
import { toast } from "@/components/Toast";
import { cn } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import {
  useConfigFile,
  useDiscardDraft,
  useDrafts,
  useStageEdit,
  useValidateFile,
  useValidationSummary,
  type FileInventoryItem,
  type StageBody,
  type ValidationResult,
} from "./api";
import { DbtProjectForm } from "./forms/DbtProjectForm";
import { BouncerForm } from "./forms/BouncerForm";
import { DagConfigForm } from "./forms/DagConfigForm";
import { PackagesForm } from "./forms/PackagesForm";
import { ParametersForm } from "./forms/ParametersForm";
import { ProfilesForm } from "./forms/ProfilesForm";
import { SqlfluffForm } from "./forms/SqlfluffForm";
import { YamllintForm } from "./forms/YamllintForm";
import { PublishDrawer } from "./PublishDrawer";

const FORM_ICON: Record<string, LucideIcon> = {
  dbt_project: Settings2,
  bouncer: ShieldCheck,
  dags: Workflow,
  packages: Package,
  profiles: KeyRound,
  yamllint: ListChecks,
  params: Gauge,
  sqlfluff: Braces,
};

interface Props {
  project: string;
  files: FileInventoryItem[];
}

export function ConfigPanel({ project, files }: Props) {
  const { canEditConfigs } = useCapabilities();
  const [selected, setSelected] = useState<string>(files[0]?.file_id ?? "dbt_airflow_variables");
  const [mode, setMode] = useState<"form" | "raw">("form");
  const [rawDraft, setRawDraft] = useState<string | null>(null);
  const [publishOpen, setPublishOpen] = useState(false);
  const [validation, setValidation] = useState<ValidationResult | null>(null);

  const fileQuery = useConfigFile(project, selected);
  const stage = useStageEdit(project);
  const validate = useValidateFile(project);
  const discard = useDiscardDraft(project);
  const drafts = useDrafts(project);
  const valSummary = useValidationSummary(project);

  const view = fileQuery.data ?? null;
  const stagedIds = new Set((drafts.data?.drafts ?? []).map((d) => d.file_id));

  useEffect(() => {
    setRawDraft(null);
    setValidation(null);
    setMode("form"); // Phase 2: the structured form is the default view
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, view?.sha]);

  const stageBody = async (body: StageBody) => {
    try {
      const res = await stage.mutateAsync({
        fileId: selected,
        body: { ...body, base_sha: body.base_sha ?? view?.sha ?? null },
      });
      toast.success(`Staged ${res.filename} (${res.changed ? "changes" : "no-op"})`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not stage the edit");
    }
  };

  const stageRaw = async () => {
    if (rawDraft === null) return;
    await stageBody({ raw: rawDraft });
  };

  const runValidate = async () => {
    try {
      const result = await validate.mutateAsync(selected);
      setValidation(result);
    } catch {
      toast.error("Validation failed to run");
    }
  };

  const fileStatus = (fileId: string) => valSummary.data?.files?.[fileId];

  return (
    <div className="flex flex-col gap-4 lg:flex-row">
      {/* file rail */}
      <aside className="w-full shrink-0 lg:w-72">
        <div className="rounded-lg border border-border bg-card">
          <div className="border-b border-border px-3 py-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Configuration files
          </div>
          <ul className="p-2">
            {files.map((f) => {
              const active = f.file_id === selected;
              const Icon = FORM_ICON[f.form ?? ""] ?? (f.kind === "ini" ? Braces : FileCode2);
              const st = fileStatus(f.file_id);
              return (
                <li key={f.file_id}>
                  <button
                    onClick={() => setSelected(f.file_id)}
                    className={cn(
                      "mb-1 flex w-full items-start gap-2.5 rounded-md border px-2.5 py-2 text-left transition-colors",
                      active
                        ? "border-primary/50 bg-primary/10"
                        : "border-transparent hover:border-border/60 hover:bg-muted/30",
                    )}
                  >
                    <span
                      className={cn(
                        "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded",
                        active ? "bg-primary/15 text-primary" : "bg-muted/40 text-muted-foreground",
                      )}
                    >
                      {f.has_secrets ? <KeyRound className="h-3.5 w-3.5" /> : <Icon className="h-3.5 w-3.5" />}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-mono text-xs text-foreground">{f.filename}</span>
                      <span className="mt-1 flex flex-wrap gap-1">
                        {stagedIds.has(f.file_id) && <Badge tone="warning">staged</Badge>}
                        {!f.present && <Badge tone="neutral">absent</Badge>}
                        {f.has_secrets && <Badge tone="warning"><ShieldCheck className="mr-0.5 h-2.5 w-2.5" />secrets</Badge>}
                        {st?.status === "clean" && f.present && (
                          <Badge tone="success"><CheckCircle2 className="mr-0.5 h-2.5 w-2.5" />clean</Badge>
                        )}
                        {st?.status === "warnings" && <Badge tone="warning">{st.warnings} warning{st.warnings === 1 ? "" : "s"}</Badge>}
                        {st?.status === "error" && <Badge tone="destructive">{st.errors} error{st.errors === 1 ? "" : "s"}</Badge>}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
        <Button className="mt-3 w-full" onClick={() => setPublishOpen(true)}>
          <Send className="mr-1.5 h-3.5 w-3.5" />
          Publish ({(drafts.data?.drafts ?? []).length} file(s))
        </Button>
      </aside>

      {/* editor pane */}
      <section className="min-w-0 flex-1">
        {fileQuery.isLoading || !view ? (
          <div className="flex h-64 items-center justify-center rounded-lg border border-border bg-card">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <div className="rounded-lg border border-border bg-card">
            <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
              <div>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm text-foreground">{view.filename}</span>
                  {stagedIds.has(selected) && <Badge tone="warning">staged</Badge>}
                  {view.has_secrets && <Badge tone="warning">credentials masked</Badge>}
                  {!view.editable && <Badge tone="neutral"><Lock className="mr-1 h-3 w-3" />read-only</Badge>}
                </div>
                <p className="mt-0.5 text-xs text-muted-foreground">{view.description}</p>
              </div>
              <div className="flex items-center gap-2">
                {view.form && (
                  <div className="flex items-center rounded-md border border-border">
                    <button
                      className={cn("px-3 py-1 text-xs", mode === "form" ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground")}
                      onClick={() => setMode("form")}
                    >
                      Form
                    </button>
                    <button
                      className={cn("flex items-center gap-1 border-l border-border px-3 py-1 text-xs", mode === "raw" ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground")}
                      onClick={() => {
                        setRawDraft(view.raw ?? "");
                        setMode("raw");
                      }}
                    >
                      Advanced
                      <Badge tone="neutral" className="px-1 py-0 text-[10px]">YAML</Badge>
                    </button>
                  </div>
                )}
                <Button variant="outline" size="sm" onClick={runValidate} disabled={validate.isPending}>
                  {validate.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <CheckCircle2 className="mr-1 h-3.5 w-3.5" />}
                  Validate
                </Button>
              </div>
            </header>

            <div className="p-4">
              {!view.present ? (
                <div className="rounded-md border border-border/60 bg-muted/20 px-3 py-6 text-center text-sm text-muted-foreground">
                  <Layers3 className="mx-auto h-8 w-8" />
                  <p className="mt-2">{view.filename} is not present in this project.</p>
                </div>
              ) : mode === "form" ? (
                <FormDispatch view={view} canEdit={canEditConfigs && view.editable} onSave={stageBody} saving={stage.isPending} />
              ) : (
                <div className="flex flex-col gap-3">
                  <YamlEditor
                    value={rawDraft ?? view.raw ?? ""}
                    onChange={setRawDraft}
                    readOnly={!canEditConfigs || !view.editable}
                    maskedNote={view.raw_is_masked}
                  />
                  {canEditConfigs && view.editable && (
                    <div className="flex justify-end">
                      <Button onClick={stageRaw} disabled={rawDraft === null || rawDraft === view.raw || stage.isPending}>
                        {stage.isPending ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Pencil className="mr-1.5 h-3.5 w-3.5" />}
                        Stage changes
                      </Button>
                    </div>
                  )}
                  {!canEditConfigs && (
                    <div className="flex items-center gap-2 rounded-md border border-border/60 bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
                      <Lock className="h-3.5 w-3.5" />
                      Your role is read-only — Administrators and Users can edit and publish.
                    </div>
                  )}
                </div>
              )}

              {validation && (
                <div className="mt-4 rounded-md border border-border/60">
                  <div className="flex items-center justify-between border-b border-border/60 px-3 py-2">
                    <span className="text-xs font-semibold text-foreground">Validation — {validation.file}</span>
                    {validation.ok ? (
                      <Badge tone="success">clean</Badge>
                    ) : (
                      <Badge tone="destructive">
                        {validation.error_count} error(s), {validation.warning_count} warning(s)
                      </Badge>
                    )}
                  </div>
                  <div className="flex flex-col gap-1 p-3">
                    {validation.findings.length === 0 && (
                      <span className="text-xs text-muted-foreground">No findings.</span>
                    )}
                    {validation.findings.map((f, i) => (
                      <div key={i} className="rounded border border-border/60 px-2 py-1 text-xs text-muted-foreground">
                        <span className="font-mono">{f.loc}</span> · {f.level} · {f.rule}: {f.message}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {stagedIds.has(selected) && canEditConfigs && (
                <div className="mt-4 flex items-center justify-between rounded-md border border-warning/40 bg-warning/10 px-3 py-2">
                  <span className="text-xs text-warning">
                    This file has staged changes — open Publish to review the diff.
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => discard.mutate(selected, { onSuccess: () => toast.info("Draft discarded") })}
                  >
                    Discard draft
                  </Button>
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      <PublishDrawer project={project} open={publishOpen} onClose={() => setPublishOpen(false)} />
    </div>
  );
}

function FormDispatch({
  view,
  canEdit,
  onSave,
  saving,
}: {
  view: NonNullable<ReturnType<typeof useConfigFile>["data"]>;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}) {
  switch (view.form) {
    case "dbt_project":
      return <DbtProjectForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "bouncer":
      return <BouncerForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "dags":
      return <DagConfigForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "packages":
      return <PackagesForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "profiles":
      return <ProfilesForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "yamllint":
      return <YamllintForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "params":
      return <ParametersForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    case "sqlfluff":
      return <SqlfluffForm view={view} canEdit={canEdit} onSave={onSave} saving={saving} />;
    default:
      return null;
  }
}
