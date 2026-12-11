import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, ArrowLeft, ArrowRight, Check, Database, Loader2, Play, RefreshCw, Plus, Square, Trash2, Waves } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { Card, CardContent } from "@/components/Card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/Dialog";
import { toast } from "@/components/Toast";
import { cn } from "@/lib/utils";
import {
  discoverTables,
  errorText,
  fetchPipelines,
  testConnection,
  usePipelineActions,
  usePipelines,
  useStreamingConfig,
  withTimeout,
  type ConnectionCheck,
  type Pipeline,
  type PipelineInput,
  type SourceTable,
  type SourceType,
  type StreamingConfig,
} from "@/routes/streaming/api";

const ACTIVE = new Set(["RUNNING", "PENDING", "SCHEDULED", "DOING_SAVEPOINT"]);
const REPL_NAME = /^[a-z_][a-z0-9_]{0,62}$/;
const input = "w-full rounded-md border border-border bg-background px-3 py-2 text-sm";
const label = "mb-1 block text-xs font-medium text-muted-foreground";

export function DataStreaming() {
  const config = useStreamingConfig();
  const [wizardOpen, setWizardOpen] = useState(false);

  if (config.isLoading) {
    return <div className="p-6 text-sm text-muted-foreground">Loading…</div>;
  }
  if (config.error || !config.data) {
    return (
      <div className="p-6">
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Data streaming is not available for this platform.
          </CardContent>
        </Card>
      </div>
    );
  }
  const cfg = config.data;

  return (
    <div className="space-y-4 p-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Data Streaming Initialization</h1>
          <p className="text-sm text-muted-foreground">
            Stream changes from operational databases into {cfg.sink?.label ?? "the warehouse"} as they happen.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <EngineBadge config={cfg} />
          <Button variant="outline" size="sm" asChild>
            <Link to="/data-streaming">Engine console</Link>
          </Button>
          {!wizardOpen && cfg.sink && (
            <Button size="sm" onClick={() => setWizardOpen(true)}>
              <Plus className="h-4 w-4" />
              New pipeline
            </Button>
          )}
        </div>
      </header>

      {!cfg.sink && (
        <Notice>
          Streaming into the {cfg.warehouse} warehouse is not supported yet. The engine is running, but pipelines cannot be
          created from here.
        </Notice>
      )}
      {!cfg.engine.reachable && <Notice>The streaming engine is not reachable: {cfg.engine.error}</Notice>}

      {wizardOpen && cfg.sink ? <Wizard config={cfg} onClose={() => setWizardOpen(false)} /> : <Pipelines />}
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>{children}</span>
    </div>
  );
}

function EngineBadge({ config }: { config: StreamingConfig }) {
  const e = config.engine;
  if (!e.reachable) return <Badge tone="destructive">Engine unreachable</Badge>;
  return (
    <Badge tone="neutral" title={`SeaTunnel ${e.version ?? ""}`}>
      {e.workers ?? "0"} worker{e.workers === "1" ? "" : "s"} · {e.running_jobs ?? "0"} running
    </Badge>
  );
}

const STARTING_STALE_MS = 10 * 60 * 1000;

function startingOnServer(p: Pipeline): boolean {
  if (p.desired_state !== "starting" || !p.updated_at) return false;
  return Date.now() - new Date(p.updated_at).getTime() < STARTING_STALE_MS;
}

function stateTone(state: string): "success" | "destructive" | "info" | "neutral" {
  if (state === "RUNNING") return "success";
  if (state === "FAILED" || state === "UNKNOWN") return "destructive";
  if (ACTIVE.has(state)) return "info";
  return "neutral";
}

function Pipelines() {
  const pipelines = usePipelines();
  const actions = usePipelineActions();
  const [confirming, setConfirming] = useState<string | null>(null);
  const rows = pipelines.data?.pipelines ?? [];

  const run = (fn: Promise<unknown>, ok: string) =>
    fn.then(() => toast.success(ok)).catch((err) => toast.error(errorText(err)));

  if (pipelines.isLoading) return <div className="text-sm text-muted-foreground">Loading pipelines…</div>;
  if (pipelines.error) return <Notice>Could not load pipelines: {errorText(pipelines.error)}</Notice>;
  if (rows.length === 0) {
    return (
      <Card>
        <CardContent className="flex flex-col items-center gap-2 p-10 text-center">
          <Waves className="h-8 w-8 text-muted-foreground" />
          <div className="text-sm font-medium">No streaming pipelines yet</div>
          <p className="max-w-md text-xs text-muted-foreground">
            A pipeline reads the change log of a database and keeps the warehouse tables up to date. Use “New pipeline” to
            connect the first source.
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardContent className="overflow-x-auto p-0">
        <table className="w-full text-sm">
          <thead className="border-b border-border text-left text-xs text-muted-foreground">
            <tr>
              <th className="px-4 py-2 font-medium">Pipeline</th>
              <th className="px-4 py-2 font-medium">Source</th>
              <th className="px-4 py-2 font-medium">Destination</th>
              <th className="px-4 py-2 font-medium">State</th>
              <th className="px-4 py-2 text-right font-medium">Rows read / written</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody>
            {rows.map((p: Pipeline) => {
              const state = p.status?.state ?? "UNKNOWN";
              const active = ACTIVE.has(state);
              const stuck = active && p.desired_state === "stopped";
              const starting =
                (actions.start.isPending && actions.start.variables === p.name) || startingOnServer(p);
              const stopVars = actions.stop.variables;
              const stopping =
                actions.stop.isPending && (typeof stopVars === "string" ? stopVars : stopVars?.name) === p.name;
              const working = starting || stopping;
              const problem = p.status?.error || p.last_error;
              return (
                <tr key={p.name} className="border-b border-border last:border-0 align-top">
                  <td className="px-4 py-3">
                    <div className="font-medium">{p.name}</div>
                    {p.description && <div className="text-xs text-muted-foreground">{p.description}</div>}
                    {starting && (
                      <div className="mt-1 max-w-sm text-xs text-muted-foreground" role="status">
                        {p.job_id
                          ? "Resuming from the last saved position. This can take a minute or two."
                          : "Submitting the job to the streaming engine. This can take a minute or two."}
                      </div>
                    )}
                    {stopping && (
                      <div className="mt-1 max-w-sm text-xs text-muted-foreground" role="status">
                        Saving the current position and stopping the job.
                      </div>
                    )}
                    {problem && !working && (
                      <div className="mt-1 max-w-sm break-words text-xs text-destructive">{problem}</div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-xs">
                    <div>{p.source_type}</div>
                    <div className="text-muted-foreground">
                      {p.source.host}:{p.source.port}/{p.source.database} · {p.source.tables.length} table
                      {p.source.tables.length === 1 ? "" : "s"}
                    </div>
                  </td>
                  <td className="px-4 py-3 text-xs">
                    <div>{p.sink_type}</div>
                    <div className="text-muted-foreground">
                      {p.sink.project}.{p.sink.dataset}
                      {p.sink.dataset_per_schema ? "_<schema>" : ""} · {p.sink.write_mode}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <Badge tone={working || stuck ? "info" : stateTone(state)}>
                      {working && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
                      {starting
                        ? p.job_id
                          ? "resuming"
                          : "starting"
                        : stopping || stuck
                          ? "stopping"
                          : state.replace(/_/g, " ").toLowerCase()}
                    </Badge>
                  </td>
                  <td className="px-4 py-3 text-right text-xs tabular-nums">
                    {p.status?.rows_read ?? "–"} / {p.status?.rows_written ?? "–"}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex justify-end gap-1">
                      {active ? (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={working}
                          title={
                            stuck
                              ? "The engine has not stopped the job. Force stop cancels it; it resumes from its last checkpoint."
                              : undefined
                          }
                          onClick={() =>
                            actions.stop
                              .mutateAsync({ name: p.name, force: stuck })
                              .then((res) => {
                                const now = res.status?.state ?? "UNKNOWN";
                                if (ACTIVE.has(now)) toast.error(`${p.name} is still ${now.toLowerCase()}. Use Force stop.`);
                                else toast.success(`${p.name} stopped`);
                              })
                              .catch((err) => toast.error(errorText(err)))
                          }
                        >
                          {stopping ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3.5 w-3.5" />}
                          {stopping ? "Stopping…" : stuck ? "Force stop" : "Stop"}
                        </Button>
                      ) : (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={working}
                          onClick={() => run(actions.start.mutateAsync(p.name), `${p.name} started`)}
                        >
                          {starting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                          {starting ? (p.job_id ? "Resuming…" : "Starting…") : p.job_id ? "Resume" : "Start"}
                        </Button>
                      )}
                      <Button variant="ghost" size="icon" aria-label={`Delete ${p.name}`} onClick={() => setConfirming(p.name)}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </CardContent>
      <DeleteDialog
        name={confirming}
        busy={actions.remove.isPending}
        onCancel={() => setConfirming(null)}
        onConfirm={(name) =>
          run(actions.remove.mutateAsync(name), `${name} deleted`).finally(() => setConfirming(null))
        }
      />
    </Card>
  );
}

function DeleteDialog({
  name,
  busy,
  onCancel,
  onConfirm,
}: {
  name: string | null;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (name: string) => void;
}) {
  const [typed, setTyped] = useState("");
  useEffect(() => setTyped(""), [name]);
  const ready = typed === "DELETE" && !busy;
  return (
    <Dialog open={name !== null} onOpenChange={(open) => !open && onCancel()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete {name}?</DialogTitle>
          <DialogDescription>
            The job is stopped and the pipeline, its stored credentials and its position in the change log are removed.
            The tables in the warehouse and the replication slot in the source database are kept.
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (ready && name) onConfirm(name);
          }}
        >
          <label className="block">
            <span className={label}>Type DELETE to confirm</span>
            <input
              className={cn(input, "font-mono")}
              autoFocus
              autoComplete="off"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </label>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
              Cancel
            </Button>
            <Button type="submit" variant="destructive" size="sm" disabled={!ready}>
              {busy ? "Deleting…" : "Delete pipeline"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const STEPS = ["Source", "Connection", "Tables", "Destination"] as const;

interface Draft {
  sourceType: string;
  name: string;
  description: string;
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
  slotName: string;
  publicationName: string;
  tables: string;
  startupMode: string;
  dataset: string;
  tablePrefix: string;
  writeMode: string;
  start: boolean;
}

interface ProgressStep {
  label: string;
  state: "pending" | "running" | "done" | "error";
  detail?: string;
}

function parseTables(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((t) => t.trim())
    .filter(Boolean);
}

function Wizard({ config, onClose }: { config: StreamingConfig; onClose: () => void }) {
  const sink = config.sink!;
  const actions = usePipelineActions();
  const [step, setStep] = useState(0);
  const [draft, setDraft] = useState<Draft>({
    sourceType: "",
    name: "",
    description: "",
    host: "",
    port: "",
    database: "",
    username: "",
    password: "",
    slotName: "",
    publicationName: "",
    tables: "",
    startupMode: "initial",
    dataset: sink.default_dataset,
    tablePrefix: "",
    writeMode: sink.write_modes[0]?.key ?? "append",
    start: true,
  });
  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));
  const source = config.sources.find((s) => s.key === draft.sourceType);
  const tables = useMemo(() => parseTables(draft.tables), [draft.tables]);
  const datasets = useMemo(() => {
    const fallback = source?.default_schema ?? "";
    const schemas = new Set(tables.map((t) => (t.includes(".") ? t.split(".")[0] : fallback)));
    return [...schemas].sort().map((s) => `${draft.dataset}_${s}`);
  }, [tables, draft.dataset, source]);

  const stepValid = [
    Boolean(source),
    /^[a-z][a-z0-9_]{1,48}[a-z0-9]$/.test(draft.name) &&
      Boolean(draft.host && draft.database && draft.username && draft.password) &&
      (draft.sourceType !== "postgresql" || (REPL_NAME.test(draft.slotName) && REPL_NAME.test(draft.publicationName))),
    tables.length > 0,
    /^[A-Za-z_][A-Za-z0-9_]*$/.test(draft.dataset),
  ][step];

  const [progress, setProgress] = useState<ProgressStep[] | null>(null);
  const [finished, setFinished] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const save = async (body: PipelineInput) => {
    const steps: ProgressStep[] = [
      { label: "Save the pipeline and store the credentials", state: "running" },
      ...(body.start
        ? ([
            { label: "Submit the job to the streaming engine", state: "pending" },
            { label: "Wait for the engine to start reading", state: "pending" },
          ] as ProgressStep[])
        : []),
    ];
    const update = (i: number, patch: Partial<ProgressStep>) => {
      steps[i] = { ...steps[i], ...patch };
      if (alive.current) setProgress([...steps]);
    };
    const fail = (i: number, detail: string) => {
      update(i, { state: "error", detail });
      if (alive.current) setFinished(true);
    };
    setFinished(false);
    setProgress([...steps]);

    try {
      await withTimeout(actions.create.mutateAsync({ ...body, start: false }), 45, "The control plane");
    } catch (err) {
      return fail(0, errorText(err));
    }
    update(0, { state: "done" });
    if (!body.start) {
      if (alive.current) setFinished(true);
      return;
    }

    update(1, {
      state: "running",
      detail: `The engine reads the structure of ${tables.length} table${tables.length === 1 ? "" : "s"} first. With many tables this can take a few minutes.`,
    });
    try {
      await withTimeout(actions.start.mutateAsync(body.name), 320, "The streaming engine");
    } catch (err) {
      return fail(1, `${errorText(err)}. The pipeline is saved but not started.`);
    }
    update(1, { state: "done", detail: undefined });

    update(2, { state: "running", detail: "Engine state: submitted" });
    for (let attempt = 0; attempt < 60 && alive.current; attempt++) {
      await new Promise((r) => setTimeout(r, 3000));
      try {
        const p = (await fetchPipelines()).pipelines.find((x) => x.name === body.name);
        const state = p?.status?.state ?? "UNKNOWN";
        const text = `Engine state: ${state.replace(/_/g, " ").toLowerCase()}`;
        if (state === "RUNNING") {
          update(2, { state: "done", detail: `${text}. Existing rows are copied first, then changes follow.` });
          if (alive.current) setFinished(true);
          return;
        }
        if (state === "FAILED" || state === "CANCELED") {
          return fail(2, `${text}. ${p?.status?.error || p?.last_error || "The engine gave no reason."}`);
        }
        update(2, { detail: text });
      } catch (err) {
        update(2, { detail: `Could not read the state: ${errorText(err)}` });
      }
    }
    fail(2, "The job has not reached the running state after 3 minutes. Check its state in the pipeline list.");
  };

  const submit = () => {
    const body: PipelineInput = {
      name: draft.name,
      description: draft.description || undefined,
      source_type: draft.sourceType,
      source: {
        host: draft.host.trim(),
        port: draft.port ? Number(draft.port) : source?.default_port,
        database: draft.database.trim(),
        tables,
        startup_mode: draft.startupMode,
        ...(draft.sourceType === "postgresql"
          ? { slot_name: draft.slotName, publication_name: draft.publicationName }
          : {}),
      },
      sink: { dataset: draft.dataset.trim(), table_prefix: draft.tablePrefix.trim(), write_mode: draft.writeMode },
      credentials: { username: draft.username, password: draft.password },
      start: draft.start,
    };
    void save(body);
  };

  if (progress) {
    const failedAt = progress.findIndex((p) => p.state === "error");
    return (
      <Card>
        <CardContent className="space-y-5 p-6">
          <div className="text-sm font-medium">
            {!finished ? `Creating ${draft.name}…` : failedAt >= 0 ? `${draft.name} needs attention` : `${draft.name} is ready`}
          </div>
          <ol className="space-y-3" aria-live="polite">
            {progress.map((p) => (
              <li key={p.label} className="flex items-start gap-3 text-sm">
                <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center">
                  {p.state === "done" && <Check className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />}
                  {p.state === "running" && <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />}
                  {p.state === "error" && <AlertTriangle className="h-4 w-4 text-destructive" />}
                  {p.state === "pending" && <span className="h-1.5 w-1.5 rounded-full bg-border" />}
                </span>
                <span className="min-w-0">
                  <span className={cn("block", p.state === "pending" && "text-muted-foreground")}>{p.label}</span>
                  {p.detail && (
                    <span
                      className={cn(
                        "block break-words text-xs",
                        p.state === "error" ? "text-destructive" : "text-muted-foreground",
                      )}
                    >
                      {p.detail}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ol>
          <div className="flex items-center justify-between border-t border-border pt-4">
            {finished && (failedAt === 0 || failedAt === 1) ? (
              <Button
                variant="ghost"
                size="sm"
                disabled={actions.remove.isPending}
                onClick={() => {
                  const back = () => {
                    setStep(failedAt === 1 ? 2 : 1);
                    setProgress(null);
                  };
                  if (failedAt === 1) actions.remove.mutateAsync(draft.name).then(back, back);
                  else back();
                }}
              >
                <ArrowLeft className="h-4 w-4" />
                {failedAt === 1 ? "Discard and change the settings" : "Back to the form"}
              </Button>
            ) : (
              <span className="text-xs text-muted-foreground">
                {finished ? "" : "You can leave this page; the pipeline keeps starting in the background."}
              </span>
            )}
            <Button size="sm" variant={finished ? "default" : "outline"} onClick={onClose}>
              {finished ? "Go to pipelines" : "Continue in the background"}
            </Button>
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardContent className="space-y-5 p-6">
        <ol className="flex flex-wrap gap-2" aria-label="Steps">
          {STEPS.map((s, i) => (
            <li
              key={s}
              aria-current={i === step ? "step" : undefined}
              className={cn(
                "flex items-center gap-2 rounded-full border px-3 py-1 text-xs",
                i === step
                  ? "border-primary bg-primary/10 font-medium text-foreground"
                  : i < step
                    ? "border-border text-foreground"
                    : "border-border text-muted-foreground",
              )}
            >
              {i < step ? <Check className="h-3 w-3" /> : <span className="tabular-nums">{i + 1}</span>}
              {s}
            </li>
          ))}
        </ol>

        {step === 0 && <SourceStep sources={config.sources} selected={draft.sourceType} onSelect={(k) => set({ sourceType: k })} />}

        {step === 1 && source && (
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="Pipeline name" hint="Lowercase letters, digits and underscores">
              <input className={input} value={draft.name} placeholder="orders_cdc" onChange={(e) => set({ name: e.target.value })} />
            </Field>
            <Field label="Description (optional)">
              <input className={input} value={draft.description} onChange={(e) => set({ description: e.target.value })} />
            </Field>
            <Field label="Host">
              <input className={input} value={draft.host} placeholder="db.internal" onChange={(e) => set({ host: e.target.value })} />
            </Field>
            <Field label="Port">
              <input
                className={input}
                inputMode="numeric"
                value={draft.port}
                placeholder={String(source.default_port)}
                onChange={(e) => set({ port: e.target.value.replace(/\D/g, "") })}
              />
            </Field>
            <Field label="Database">
              <input className={input} value={draft.database} onChange={(e) => set({ database: e.target.value })} />
            </Field>
            <div />
            <Field label="Username">
              <input className={input} autoComplete="off" value={draft.username} onChange={(e) => set({ username: e.target.value })} />
            </Field>
            <Field label="Password" hint="Stored in the platform secret vault, never in the control plane database">
              <input
                className={input}
                type="password"
                autoComplete="new-password"
                value={draft.password}
                onChange={(e) => set({ password: e.target.value })}
              />
            </Field>
            {draft.sourceType === "postgresql" && (
              <>
                <Field
                  label="Replication slot"
                  hint="Used by this pipeline only. An existing slot (pgoutput) is reused; otherwise it is created on first start."
                >
                  <input
                    className={cn(input, "font-mono")}
                    value={draft.slotName}
                    placeholder="data_streaming_slot_orders"
                    onChange={(e) => set({ slotName: e.target.value.trim().toLowerCase() })}
                  />
                </Field>
                <Field label="Publication" hint="Must already exist in the database and cover the chosen tables.">
                  <input
                    className={cn(input, "font-mono")}
                    value={draft.publicationName}
                    placeholder="data_replication_publication"
                    onChange={(e) => set({ publicationName: e.target.value.trim().toLowerCase() })}
                  />
                </Field>
              </>
            )}
            {draft.sourceType === "postgresql" && (
              <div className="md:col-span-2">
                <ConnectionTest
                  ready={Boolean(stepValid)}
                  signature={[draft.host, draft.port, draft.database, draft.username, draft.password, draft.slotName, draft.publicationName].join("|")}
                  run={() =>
                    testConnection({
                      source_type: draft.sourceType,
                      source: {
                        host: draft.host.trim(),
                        port: draft.port ? Number(draft.port) : source.default_port,
                        database: draft.database.trim(),
                        slot_name: draft.slotName,
                        publication_name: draft.publicationName,
                      },
                      credentials: { username: draft.username, password: draft.password },
                    }).then((r) => r.checks)
                  }
                />
              </div>
            )}
          </div>
        )}

        {step === 2 && source && (
          <div className="space-y-4">
            <TablePicker
              source={source}
              canLoad={draft.sourceType === "postgresql"}
              load={() =>
                discoverTables({
                  source_type: draft.sourceType,
                  source: {
                    host: draft.host.trim(),
                    port: draft.port ? Number(draft.port) : source.default_port,
                    database: draft.database.trim(),
                  },
                  credentials: { username: draft.username, password: draft.password },
                }).then((r) => r.tables)
              }
              value={draft.tables}
              onChange={(text) => set({ tables: text })}
            />
            <Field label="Start from">
              <select className={input} value={draft.startupMode} onChange={(e) => set({ startupMode: e.target.value })}>
                <option value="initial">Existing rows first, then changes (recommended)</option>
                <option value="latest">Only changes from now on</option>
              </select>
            </Field>
            <p className="text-xs text-muted-foreground">{tables.length} table{tables.length === 1 ? "" : "s"} selected.</p>
            {tables.length > 200 && (
              <p className="text-xs text-amber-700 dark:text-amber-400">
                More than 200 tables in one pipeline. It will work, but all tables share one job: the first load takes
                longer and a problem with one table pauses all of them. Consider one pipeline per schema.
              </p>
            )}
          </div>
        )}

        {step === 3 && source && (
          <div className="space-y-4">
            <div className="grid gap-4 md:grid-cols-2">
              <Field label={sink.project_label ?? `${sink.label} project`}>
                <input className={cn(input, "text-muted-foreground")} value={sink.project} readOnly />
              </Field>
              <Field
                label={source.has_schema ? `${sink.dataset_label ?? "Dataset"} prefix` : (sink.dataset_label ?? "Dataset")}
                hint={
                  source.has_schema
                    ? `One ${(sink.dataset_label ?? "dataset").toLowerCase()} per source schema, created automatically: ${datasets.slice(0, 3).join(", ")}${datasets.length > 3 ? ` and ${datasets.length - 3} more` : ""}`
                    : undefined
                }
              >
                <input className={input} value={draft.dataset} onChange={(e) => set({ dataset: e.target.value })} />
              </Field>
              <Field label="Table prefix (optional)">
                <input className={input} value={draft.tablePrefix} placeholder="cdc_" onChange={(e) => set({ tablePrefix: e.target.value })} />
              </Field>
            </div>
            <fieldset className="space-y-2">
              <legend className={label}>How changes are written</legend>
              {sink.write_modes.map((m) => (
                <label
                  key={m.key}
                  className={cn(
                    "flex cursor-pointer items-start gap-3 rounded-md border p-3",
                    draft.writeMode === m.key ? "border-primary bg-primary/5" : "border-border",
                  )}
                >
                  <input
                    type="radio"
                    name="write-mode"
                    className="mt-1"
                    checked={draft.writeMode === m.key}
                    onChange={() => set({ writeMode: m.key })}
                  />
                  <span>
                    <span className="block text-sm font-medium">{m.label}</span>
                    <span className="block text-xs text-muted-foreground">{m.hint}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <div className="rounded-md border border-border bg-muted/40 p-3 text-xs">
              <div className="mb-1 font-medium">Summary</div>
              {source.label} {draft.host}:{draft.port || source.default_port}/{draft.database} · {tables.length} table
              {tables.length === 1 ? "" : "s"} → {sink.project}.{draft.dataset}
              {source.has_schema ? "_<schema>" : ""}.{draft.tablePrefix}
              {"<table>"}
              {source.has_schema && (
                <div className="mt-1 text-muted-foreground">
                  {datasets.length} dataset{datasets.length === 1 ? "" : "s"}: {datasets.join(", ")}
                </div>
              )}
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={draft.start} onChange={(e) => set({ start: e.target.checked })} />
              Start the pipeline right after saving
            </label>
          </div>
        )}

        <div className="flex items-center justify-between border-t border-border pt-4">
          <Button variant="ghost" size="sm" onClick={step === 0 ? onClose : () => setStep(step - 1)}>
            <ArrowLeft className="h-4 w-4" />
            {step === 0 ? "Cancel" : "Back"}
          </Button>
          {step < STEPS.length - 1 ? (
            <Button size="sm" disabled={!stepValid} onClick={() => setStep(step + 1)}>
              Next
              <ArrowRight className="h-4 w-4" />
            </Button>
          ) : (
            <Button size="sm" disabled={!stepValid} onClick={submit}>
              {draft.start ? "Create and start" : "Create pipeline"}
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function ConnectionTest({
  ready,
  signature,
  run,
}: {
  ready: boolean;
  signature: string;
  run: () => Promise<ConnectionCheck[]>;
}) {
  const [checks, setChecks] = useState<ConnectionCheck[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setChecks(null);
    setError(null);
  }, [signature]);
  const start = () => {
    setBusy(true);
    setError(null);
    withTimeout(run(), 40, "The database")
      .then(setChecks)
      .catch((err) => setError(errorText(err)))
      .finally(() => setBusy(false));
  };
  const failed = checks?.filter((c) => c.status === "fail").length ?? 0;
  return (
    <div className="space-y-3 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="outline" size="sm" disabled={!ready || busy} onClick={start}>
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Database className="h-3.5 w-3.5" />}
          {busy ? "Testing…" : "Test connection"}
        </Button>
        <span className="text-xs text-muted-foreground">
          {!ready
            ? "Fill in the fields above to test the connection."
            : checks
              ? failed
                ? `${failed} check${failed === 1 ? "" : "s"} failed. The pipeline will not start until ${failed === 1 ? "it is" : "they are"} fixed.`
                : "The source is ready for streaming."
              : "Checks the login, the server settings, the publication and the slot. Nothing is changed."}
        </span>
      </div>
      {error && <Notice>{error}</Notice>}
      {checks && (
        <ul className="space-y-1.5">
          {checks.map((c) => (
            <li key={c.key} className="flex items-start gap-2 text-xs">
              <span className="mt-0.5 flex h-3.5 w-3.5 shrink-0 items-center justify-center">
                {c.status === "ok" && <Check className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />}
                {c.status === "warn" && <AlertTriangle className="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />}
                {c.status === "fail" && <AlertTriangle className="h-3.5 w-3.5 text-destructive" />}
              </span>
              <span>
                <span className="font-medium">{c.label}.</span>{" "}
                <span className={c.status === "fail" ? "text-destructive" : "text-muted-foreground"}>{c.detail}</span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TablePicker({
  source,
  canLoad,
  load,
  value,
  onChange,
}: {
  source: SourceType;
  canLoad: boolean;
  load: () => Promise<SourceTable[]>;
  value: string;
  onChange: (text: string) => void;
}) {
  const [found, setFound] = useState<SourceTable[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const selected = useMemo(() => new Set(parseTables(value)), [value]);

  const fetchTables = () => {
    setLoading(true);
    setError(null);
    withTimeout(load(), 40, "The database")
      .then(setFound)
      .catch((err) => setError(errorText(err)))
      .finally(() => setLoading(false));
  };
  const started = useRef(false);
  useEffect(() => {
    if (canLoad && !started.current) {
      started.current = true;
      fetchTables();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canLoad]);

  const write = (names: Set<string>) => onChange([...names].sort().join("\n"));
  const toggle = (names: string[], on: boolean) => {
    const next = new Set(selected);
    names.forEach((n) => (on ? next.add(n) : next.delete(n)));
    write(next);
  };

  const needle = filter.trim().toLowerCase();
  const visible = (found ?? []).filter((t) => !needle || t.name.toLowerCase().includes(needle));
  const schemas = [...new Set(visible.map((t) => t.schema))];
  const usable = visible.filter((t) => !t.blocked).map((t) => t.name);
  const blockedCount = (found ?? []).filter((t) => t.blocked).length;

  return (
    <div className="space-y-3">
      {canLoad && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className={cn(label, "mb-0")}>Tables in the database</span>
            <Button variant="outline" size="sm" disabled={loading} onClick={fetchTables}>
              {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              {loading ? "Loading…" : found ? "Reload" : "Load tables"}
            </Button>
            {found && (
              <>
                <input
                  className={cn(input, "h-8 w-56 py-1 text-xs")}
                  placeholder="Filter by schema or table"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                />
                <Button variant="ghost" size="sm" onClick={() => toggle(usable, true)}>
                  Select all{needle ? " shown" : ""}
                </Button>
                <Button variant="ghost" size="sm" onClick={() => toggle(visible.map((t) => t.name), false)}>
                  Clear{needle ? " shown" : ""}
                </Button>
              </>
            )}
          </div>
          {error && <Notice>Could not load the tables: {error}. You can still enter them by hand below.</Notice>}
          {found && found.length === 0 && (
            <p className="text-xs text-muted-foreground">This user sees no tables in the database.</p>
          )}
          {found && found.length > 0 && (
            <div className="max-h-80 overflow-auto rounded-md border border-border">
              {schemas.length === 0 && <p className="p-3 text-xs text-muted-foreground">No table matches the filter.</p>}
              {schemas.map((schema) => {
                const rows = visible.filter((t) => t.schema === schema);
                const ok = rows.filter((t) => !t.blocked).map((t) => t.name);
                const chosen = ok.filter((n) => selected.has(n)).length;
                return (
                  <div key={schema} className="border-b border-border last:border-0">
                    <label className="sticky top-0 flex items-center gap-2 bg-muted px-3 py-1.5 text-xs font-medium">
                      <input
                        type="checkbox"
                        checked={ok.length > 0 && chosen === ok.length}
                        disabled={ok.length === 0}
                        onChange={(e) => toggle(ok, e.target.checked)}
                      />
                      {schema}
                      <span className="font-normal text-muted-foreground">
                        {chosen} of {rows.length}
                      </span>
                    </label>
                    <div className="grid gap-x-4 px-3 py-1.5 sm:grid-cols-2 lg:grid-cols-3">
                      {rows.map((t) => (
                        <label
                          key={t.name}
                          title={t.blocked ?? t.name}
                          className={cn("flex items-start gap-2 py-0.5 text-xs", t.blocked && "text-muted-foreground")}
                        >
                          <input
                            type="checkbox"
                            className="mt-0.5"
                            checked={selected.has(t.name)}
                            disabled={Boolean(t.blocked)}
                            onChange={(e) => toggle([t.name], e.target.checked)}
                          />
                          <span className="min-w-0 break-all">
                            {t.table}
                            {t.blocked && <span className="block text-[11px]">{t.blocked}</span>}
                          </span>
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {blockedCount > 0 && (
            <p className="text-xs text-muted-foreground">
              {blockedCount} table{blockedCount === 1 ? "" : "s"} cannot be streamed and {blockedCount === 1 ? "is" : "are"}{" "}
              greyed out with the reason.
            </p>
          )}
        </div>
      )}
      <Field
        label={canLoad ? "Selected tables (you can also type or paste here)" : "Tables"}
        hint={
          source.has_schema
            ? `One per line as schema.table. Without a schema, ${source.default_schema} is used. Up to about 200 tables per pipeline is recommended.`
            : "One table name per line. Up to about 200 tables per pipeline is recommended."
        }
      >
        <textarea
          className={cn(input, "min-h-[7rem] font-mono text-xs")}
          value={value}
          placeholder={source.has_schema ? `${source.default_schema}.orders\n${source.default_schema}.customers` : "orders\ncustomers"}
          onChange={(e) => onChange(e.target.value)}
        />
      </Field>
    </div>
  );
}

function SourceStep({
  sources,
  selected,
  onSelect,
}: {
  sources: SourceType[];
  selected: string;
  onSelect: (key: string) => void;
}) {
  const current = sources.find((s) => s.key === selected);
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3" role="radiogroup" aria-label="Source database">
        {sources.map((s) => (
          <button
            key={s.key}
            type="button"
            role="radio"
            aria-checked={selected === s.key}
            onClick={() => onSelect(s.key)}
            className={cn(
              "flex items-center gap-3 rounded-md border p-4 text-left",
              selected === s.key ? "border-primary bg-primary/5" : "border-border hover:bg-muted",
            )}
          >
            <Database className="h-5 w-5 shrink-0 text-muted-foreground" />
            <span className="text-sm font-medium">{s.label}</span>
          </button>
        ))}
      </div>
      {current && (
        <div className="rounded-md border border-border bg-muted/40 p-3 text-xs">
          <div className="mb-1 font-medium">Before you continue, the {current.label} server needs</div>
          <ul className="list-disc space-y-1 pl-5 text-muted-foreground">
            {current.requirements.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Field({ label: text, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className={label}>{text}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-muted-foreground">{hint}</span>}
    </label>
  );
}
