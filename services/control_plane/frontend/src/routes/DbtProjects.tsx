import { useEffect, useMemo, useState } from "react";
import { useQuery, useMutation } from "@tanstack/react-query";
import { Routes, Route, Link } from "react-router-dom";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/Card";
import { Button } from "@/components/Button";
import { api } from "@/lib/api";
import { ManageList } from "./dbt/ManageList";
import { ProjectDetail } from "./dbt/ProjectDetail";

type Operator = "k8s" | "gke" | "api" | "bash";

interface Project {
  id?: number;
  name?: string;
  project_name?: string;
  description?: string;
  status?: string;
  updated_at?: string;
  last_modified?: string;
}

interface PlatformDefaults {
  platform_dwh: string;
  gcp_project_id?: string;
  gcp_project_region?: string;
  gcp_project_sa_email?: string;
  data_model_repo_url: string;
  default_operator: string;
  default_namespace: string;
  operators: Record<string, boolean>;
  project_levels: string[];
  workload_platforms: string[];
  schedules: string[];
}

interface AirbyteConnectionMeta {
  connection: string;
  destination_id?: string;
  destination_version?: number | string;
  destination_name?: string;
  destination_type?: string;
  workspace_id?: string;
}

interface AirbyteConnectionsResponse {
  workspace_id?: string;
  connections: Record<string, AirbyteConnectionMeta>;
}

interface DbtProjectsProps {
  initialView?: "init" | "manage";
}

const PROJECT_NAME_RE = /^[A-Za-z0-9_]+$/;
const NONE_LABEL = "None - Basic dbt Labs Project Initialization";

function generateBranchName(length = 5): string {
  const characters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
  const today = new Date();
  const formattedDate = `${today.getFullYear().toString().slice(2)}${(today.getMonth() + 1)
    .toString()
    .padStart(2, "0")}${today.getDate().toString().padStart(2, "0")}`;
  let branchName = `DD_${formattedDate}_`;
  for (let i = 0; i < length; i++) {
    branchName += characters.charAt(Math.floor(Math.random() * characters.length));
  }
  return branchName;
}

function projectDisplayName(p: Project): string {
  return p.project_name || p.name || "";
}

// Manage list + project detail live in ./dbt (Phase 1 rebuild); this file
// keeps the /dbt/init wizard and the route shell.

export function DbtProjects({ initialView = "manage" }: DbtProjectsProps) {
  // /dbt/init → wizard; /dbt/manage → list; /dbt/new → wizard (alias)
  return (
    <Routes>
      <Route index element={initialView === "init" ? <NewProject /> : <ManageList />} />
      <Route path="new" element={<NewProject />} />
      <Route path=":name" element={<ProjectDetail />} />
    </Routes>
  );
}

function NewProject() {
  const projects = useQuery({
    queryKey: ["dbt-manage-projects"],
    queryFn: () => api.get<Project[]>("/api/dbt/manage/projects"),
  });
  return (
    <div className="space-y-6 p-6">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold tracking-tight">New dbt project</h1>
        <Button asChild variant="outline" size="sm">
          <Link to="/dbt">Back</Link>
        </Button>
      </header>
      <p className="text-xs text-muted-foreground">
        Existing projects: {projects.data?.length ?? 0}
      </p>
      <InitForm existingNames={(projects.data || []).map(projectDisplayName)} />
    </div>
  );
}

function InitForm({ existingNames }: { existingNames: string[] }) {
  const defaults = useQuery({
    queryKey: ["dbt-init-platform-defaults"],
    queryFn: () => api.get<PlatformDefaults>("/api/dbt/init/platform-defaults"),
  });
  const airbyte = useQuery({
    queryKey: ["dbt-init-airbyte-connections"],
    queryFn: () => api.get<AirbyteConnectionsResponse>("/api/dbt/init/airbyte/connections"),
    retry: false,
  });

  const [operator, setOperator] = useState<Operator>("bash");
  const [selectedConnections, setSelectedConnections] = useState<string[]>([NONE_LABEL]);
  const [connectionSearch, setConnectionSearch] = useState("");
  const [manualDwh, setManualDwh] = useState("BigQuery");
  const [form, setForm] = useState({
    dbt_project_name: "",
    dbt_project_owner: "",
    gcp_project_id: "",
    gcp_project_region: "",
    gcp_project_sa_email: "",
    motherduck_database: "",
    motherduck_schema: "",
    project_level: "DEV",
    workload_platform: "Airflow",
    branch_name: generateBranchName(5),
    platform_namespace: "data-orchestration",
    dbt_dag_schedule_interval: "@once",
    dbt_seed_enabled: false,
    dbt_source_enabled: false,
    dbt_snapshot_enabled: false,
    data_quality_enabled: false,
    airbyte_replication_flag: false,
    datahub_enabled: true,
    dbt_debug: false,
  });
  const [nameError, setNameError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!defaults.data) return;
    setForm((prev) => ({
      ...prev,
      gcp_project_id: prev.gcp_project_id || defaults.data.gcp_project_id || "",
      gcp_project_region: prev.gcp_project_region || defaults.data.gcp_project_region || "",
      gcp_project_sa_email: prev.gcp_project_sa_email || defaults.data.gcp_project_sa_email || "",
      platform_namespace: defaults.data.default_namespace || prev.platform_namespace,
    }));
    const op = (defaults.data.default_operator || "bash") as Operator;
    if (defaults.data.operators?.[op] !== false) {
      setOperator(op);
    }
    const dwh = (defaults.data.platform_dwh || "bigquery").toLowerCase();
    const label =
      dwh === "snowflake"
        ? "Snowflake"
        : dwh === "redshift"
          ? "Redshift"
          : dwh === "fabric"
            ? "Fabric"
            : dwh === "motherduck"
              ? "MotherDuck"
              : "BigQuery";
    setManualDwh(label);
  }, [defaults.data]);

  const enabledOperators = useMemo(() => {
    const ops = defaults.data?.operators || { k8s: true };
    return (["k8s", "gke", "api", "bash"] as Operator[]).filter((o) => ops[o] !== false);
  }, [defaults.data]);

  const connectionsMap = useMemo(() => {
    const fromApi = { ...(airbyte.data?.connections || {}) };
    if (!fromApi[NONE_LABEL]) {
      fromApi[NONE_LABEL] = {
        connection: "None",
        destination_version: "None",
        destination_name: "None",
        destination_type: "None",
      };
    }
    return fromApi;
  }, [airbyte.data]);

  const connectionEntries = useMemo(() => {
    // Keep "None - Basic…" first, then alphabetical.
    const entries = Object.entries(connectionsMap);
    entries.sort(([a], [b]) => {
      if (a === NONE_LABEL) return -1;
      if (b === NONE_LABEL) return 1;
      return a.localeCompare(b);
    });
    return entries;
  }, [connectionsMap]);

  const visibleConnectionEntries = useMemo(() => {
    const q = connectionSearch.trim().toLowerCase();
    if (!q) return connectionEntries;
    return connectionEntries.filter(
      ([name, meta]) =>
        selectedConnections.includes(name) ||
        name.toLowerCase().includes(q) ||
        (meta.destination_name || "").toLowerCase().includes(q) ||
        (meta.destination_type || "").toLowerCase().includes(q),
    );
  }, [connectionEntries, connectionSearch, selectedConnections]);

  const selectedMeta = useMemo(() => {
    return selectedConnections
      .map((n) => connectionsMap[n])
      .filter((m): m is AirbyteConnectionMeta => Boolean(m));
  }, [connectionsMap, selectedConnections]);

  const isNoneOnly =
    selectedConnections.length === 1 && selectedConnections[0] === NONE_LABEL;

  const destinationType = useMemo(() => {
    if (isNoneOnly) {
      return manualDwh.toLowerCase();
    }
    const real = selectedMeta.find((m) => m.connection && m.connection !== "None");
    return real?.destination_type || defaults.data?.platform_dwh || "bigquery";
  }, [isNoneOnly, manualDwh, selectedMeta, defaults.data]);

  const workspaceId = useMemo(() => {
    const firstReal = selectedConnections.find((n) => n !== NONE_LABEL);
    return (
      (firstReal && connectionsMap[firstReal]?.workspace_id) ||
      airbyte.data?.workspace_id ||
      ""
    );
  }, [selectedConnections, connectionsMap, airbyte.data]);

  const init = useMutation({
    mutationFn: (payload: Record<string, unknown>) => {
      const path = `/api/dbt/init/${operator}`;
      return api.post<{
        success?: boolean;
        output?: unknown;
        dbt_project_name?: string;
        branch_name?: string;
        branch_url?: string;
      }>(path, { operator, ...payload });
    },
  });

  function update<K extends keyof typeof form>(k: K, v: (typeof form)[K]) {
    setForm((prev) => ({ ...prev, [k]: v }));
  }

  function onProjectNameChange(v: string) {
    const cleaned = v.replace(/[^a-zA-Z0-9_]/g, "");
    update("dbt_project_name", cleaned);
    if (cleaned && !PROJECT_NAME_RE.test(cleaned)) {
      setNameError("Alphanumeric and underscore only");
    } else if (cleaned && existingNames.includes(cleaned)) {
      setNameError("A project with this name already exists");
    } else {
      setNameError(null);
    }
  }

  function toggleConnection(name: string) {
    setSelectedConnections((prev) => {
      if (name === NONE_LABEL) {
        return [NONE_LABEL];
      }
      const withoutNone = prev.filter((n) => n !== NONE_LABEL);
      if (withoutNone.includes(name)) {
        const next = withoutNone.filter((n) => n !== name);
        return next.length ? next : [NONE_LABEL];
      }
      // Same destination_type only (parity with old same-destination filter)
      const type = connectionsMap[name]?.destination_type;
      const firstSelected = withoutNone[0];
      if (type && firstSelected) {
        const firstType = connectionsMap[firstSelected]?.destination_type;
        if (firstType && firstType !== type) {
          setFormError(
            `Cannot mix destination types (${firstType} vs ${type}). Clear selection first.`,
          );
          return prev;
        }
      }
      setFormError(null);
      return [...withoutNone, name];
    });
  }

  function onPickOperator(op: Operator) {
    setOperator(op);
    setForm((prev) => ({
      ...prev,
      platform_namespace:
        op === "api"
          ? "data-dbt-server"
          : op === "k8s" || op === "gke"
            ? "data-orchestration"
            : prev.platform_namespace,
    }));
  }

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setFormError(null);
    if (!form.dbt_project_name || !form.dbt_project_owner) {
      setFormError("Project name and owner are required.");
      return;
    }
    if (!PROJECT_NAME_RE.test(form.dbt_project_name)) {
      setNameError("Alphanumeric and underscore only");
      return;
    }
    if (selectedConnections.length === 0) {
      setFormError("Select at least one Airbyte connection (or “None - Basic…”)." );
      return;
    }
    const showBq = destinationType === "bigquery";
    if (showBq && (!form.gcp_project_id || !form.gcp_project_region || !form.gcp_project_sa_email)) {
      setFormError("BigQuery profile requires project ID, region, and SA email.");
      return;
    }

    const ids = selectedConnections
      .map((n) => connectionsMap[n]?.connection)
      .filter((c): c is string => Boolean(c));
    const firstReal = selectedConnections.find((n) => n !== NONE_LABEL);
    const destName = isNoneOnly
      ? manualDwh
      : (firstReal && connectionsMap[firstReal]?.destination_name) || form.gcp_project_id || "";

    init.mutate({
      ...form,
      init_version: "2",
      data_warehouse_platform: destinationType,
      airbyte_workspace_id: isNoneOnly ? null : workspaceId || null,
      airbyte_connection_id: ids,
      airbyte_connection_name: selectedConnections.join(", "),
      airbyte_destination_name: destName,
      data_model_repository_url: defaults.data?.data_model_repo_url,
    });
  }

  const showBq = destinationType === "bigquery" || !destinationType;
  const showMotherDuck = destinationType === "motherduck";
  const connectionCount = connectionEntries.filter(([n]) => n !== NONE_LABEL).length;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Initialize dbt project</CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        <div>
          <label className="mb-2 block text-sm font-medium">Operator</label>
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
            {enabledOperators.map((op) => (
              <button
                key={op}
                type="button"
                onClick={() => onPickOperator(op)}
                className={
                  "rounded-md border px-3 py-2 text-sm font-medium transition-colors " +
                  (operator === op
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border text-muted-foreground hover:bg-muted")
                }
              >
                {op.toUpperCase()}
              </button>
            ))}
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            bash is the default; other operators follow feature flags.
          </p>
        </div>

        <form onSubmit={onSubmit} className="space-y-5">
          <section className="space-y-3">
            <h3 className="text-sm font-semibold tracking-tight">Basic information</h3>
            <Field
              label="dbt project name"
              value={form.dbt_project_name}
              onChange={onProjectNameChange}
              required
              placeholder="my_analytics"
              error={nameError || undefined}
              pattern="[A-Za-z0-9_]+"
            />
            <Field
              label="Project owner"
              value={form.dbt_project_owner}
              onChange={(v) => update("dbt_project_owner", v)}
              required
              placeholder="data-platform-team"
            />
            <SelectField
              label="Project level"
              value={form.project_level}
              options={defaults.data?.project_levels || ["DEV", "TEST", "QA", "UAT", "PROD"]}
              onChange={(v) => update("project_level", v)}
            />
          </section>

          <section className="space-y-3">
            <h3 className="text-sm font-semibold tracking-tight">Airbyte integration</h3>
            <Field
              label="Airbyte workspace ID"
              value={isNoneOnly ? "" : workspaceId}
              onChange={() => {}}
              placeholder={airbyte.isLoading ? "Loading…" : "Set when a connection is selected"}
              readOnly
            />
            <div>
              <label className="mb-1 block text-sm font-medium">
                Source connection <span className="text-destructive">*</span>
              </label>
              {airbyte.isLoading && (
                <p className="mb-2 text-xs text-muted-foreground">Loading Airbyte connections…</p>
              )}
              {airbyte.isError && (
                <p className="mb-2 text-xs text-destructive">
                  Could not load Airbyte connections (
                  {(airbyte.error as Error)?.message || "error"}). You can still pick “
                  {NONE_LABEL}”.
                </p>
              )}
              {!airbyte.isLoading && !airbyte.isError && (
                <p className="mb-2 text-xs text-muted-foreground">
                  {connectionCount} connection{connectionCount === 1 ? "" : "s"} available ·
                  multi-select limited to the same destination type
                </p>
              )}
              <input
                type="search"
                value={connectionSearch}
                onChange={(e) => setConnectionSearch(e.target.value)}
                placeholder="Search connections by name, destination or type…"
                aria-label="Search Airbyte connections"
                className="mb-2 w-full rounded-md border border-border bg-background px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-ring"
              />
              <div className="max-h-56 space-y-1 overflow-y-auto rounded-md border border-border p-2">
                {visibleConnectionEntries.length === 0 && (
                  <p className="px-2 py-1 text-xs text-muted-foreground">
                    No connections match “{connectionSearch}”.
                  </p>
                )}
                {visibleConnectionEntries.map(([name, meta]) => {
                  const checked = selectedConnections.includes(name);
                  const firstType = selectedMeta.find((m) => m.connection !== "None")
                    ?.destination_type;
                  const disabled =
                    name !== NONE_LABEL &&
                    Boolean(firstType) &&
                    Boolean(meta.destination_type) &&
                    meta.destination_type !== firstType &&
                    !checked;
                  return (
                    <label
                      key={name}
                      className={
                        "flex cursor-pointer items-start gap-2 rounded px-2 py-1 text-sm hover:bg-muted " +
                        (disabled ? "opacity-40" : "")
                      }
                    >
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={checked}
                        disabled={disabled}
                        onChange={() => toggleConnection(name)}
                      />
                      <span>
                        <span className="font-medium">{name}</span>
                        {meta.destination_type && meta.destination_type !== "None" && (
                          <span className="ml-2 text-xs text-muted-foreground">
                            {meta.destination_type}
                            {meta.destination_version != null &&
                            meta.destination_version !== "None"
                              ? ` · v${meta.destination_version}`
                              : ""}
                          </span>
                        )}
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>

            {isNoneOnly ? (
              <SelectField
                label="DWH destination"
                value={manualDwh}
                options={["BigQuery", "Snowflake", "Redshift", "Fabric", "MotherDuck"]}
                onChange={setManualDwh}
              />
            ) : (
              <Field
                label="DWH destination name"
                value={
                  (selectedConnections.find((n) => n !== NONE_LABEL) &&
                    connectionsMap[selectedConnections.find((n) => n !== NONE_LABEL)!]
                      ?.destination_name) ||
                  ""
                }
                onChange={() => {}}
                readOnly
              />
            )}

            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={form.airbyte_replication_flag}
                onChange={(e) => update("airbyte_replication_flag", e.target.checked)}
              />
              Airbyte replication (Airflow DAG sync group)
            </label>
          </section>

          {showBq && (
            <section className="space-y-3">
              <h3 className="text-sm font-semibold tracking-tight">
                Data warehouse profile (BigQuery)
              </h3>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <Field
                  label="GCP project ID"
                  value={form.gcp_project_id}
                  onChange={(v) => update("gcp_project_id", v)}
                  placeholder="my-gcp-project"
                  required
                />
                <Field
                  label="GCP region"
                  value={form.gcp_project_region}
                  onChange={(v) => update("gcp_project_region", v)}
                  placeholder="europe-central2"
                  required
                />
                <Field
                  label="SA email (impersonate)"
                  value={form.gcp_project_sa_email}
                  onChange={(v) => update("gcp_project_sa_email", v)}
                  placeholder="dbt-sa@project.iam.gserviceaccount.com"
                  required
                />
              </div>
            </section>
          )}

          {showMotherDuck && (
            <section className="space-y-3">
              <h3 className="text-sm font-semibold tracking-tight">
                Data warehouse profile (MotherDuck)
              </h3>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <Field
                  label="Database"
                  value={form.motherduck_database}
                  onChange={(v) => update("motherduck_database", v)}
                  placeholder="Platform default"
                />
                <Field
                  label="Schema"
                  value={form.motherduck_schema}
                  onChange={(v) => update("motherduck_schema", v)}
                  placeholder="Project name"
                />
              </div>
            </section>
          )}

          <section className="space-y-3">
            <h3 className="text-sm font-semibold tracking-tight">Platform configuration</h3>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <SelectField
                label="Workload platform"
                value={form.workload_platform}
                options={defaults.data?.workload_platforms || ["Airflow", "Composer"]}
                onChange={(v) => update("workload_platform", v)}
              />
              <SelectField
                label="Schedule"
                value={form.dbt_dag_schedule_interval}
                options={defaults.data?.schedules || ["@once", "@hourly", "@daily", "@weekly"]}
                onChange={(v) => update("dbt_dag_schedule_interval", v)}
              />
              <Field
                label="Namespace"
                value={form.platform_namespace}
                onChange={(v) => update("platform_namespace", v)}
                placeholder="data-orchestration"
              />
            </div>
            <Field
              label="Branch"
              value={form.branch_name}
              onChange={(v) => update("branch_name", v)}
              placeholder="DD_YYMMDD_XXXXX"
              readOnly
            />
          </section>

          <section className="space-y-3">
            <h3 className="text-sm font-semibold tracking-tight">Features & capabilities</h3>
            <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
              {(
                [
                  ["data_quality_enabled", "DBT data quality"],
                  ["dbt_seed_enabled", "DBT seed"],
                  ["dbt_source_enabled", "Source freshness"],
                  ["dbt_snapshot_enabled", "DBT snapshot"],
                  ["dbt_debug", "Debug mode"],
                  ["datahub_enabled", "Data catalog (DataHub)"],
                ] as const
              ).map(([key, label]) => (
                <label key={key} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={Boolean(form[key])}
                    onChange={(e) => update(key, e.target.checked)}
                  />
                  {label}
                </label>
              ))}
            </div>
          </section>

          {(formError || defaults.isError) && (
            <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
              {formError ||
                `Platform defaults failed: ${(defaults.error as Error)?.message || "unknown"}`}
            </div>
          )}

          <div className="flex items-center gap-2 pt-2">
            <Button
              type="submit"
              disabled={
                init.isPending ||
                !form.dbt_project_name ||
                !form.dbt_project_owner ||
                Boolean(nameError) ||
                selectedConnections.length === 0 ||
                defaults.isLoading
              }
            >
              {init.isPending ? "Initializing…" : "Initialize project"}
            </Button>
            <span className="text-xs text-muted-foreground">
              POSTs to <code>/api/dbt/init/{operator}</code> · DWH {destinationType}
            </span>
          </div>
        </form>

        {init.isError && (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
            <strong>Failed:</strong>{" "}
            {(init.error as Error)?.message || "Unknown error"}
          </div>
        )}
        {init.isSuccess && init.data && (
          <div className="rounded-md border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm text-foreground">
            <strong>Initialized.</strong>{" "}
            <code className="font-mono">
              {init.data.dbt_project_name ?? form.dbt_project_name}
            </code>{" "}
            on branch <code>{init.data.branch_name ?? form.branch_name}</code>
            {init.data.branch_url && (
              <>
                .{" "}
                <a
                  className="underline"
                  href={init.data.branch_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open branch
                </a>
              </>
            )}
            .
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Field({
  label,
  value,
  onChange,
  required,
  placeholder,
  error,
  pattern,
  readOnly,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  required?: boolean;
  placeholder?: string;
  error?: string;
  pattern?: string;
  readOnly?: boolean;
}) {
  return (
    <label className="block">
      <span className="mb-1 block text-sm font-medium">
        {label}
        {required && <span className="ml-1 text-destructive">*</span>}
      </span>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required={required}
        placeholder={placeholder}
        pattern={pattern}
        readOnly={readOnly}
        className={
          "w-full rounded-md border bg-background px-3 py-2 text-sm outline-none placeholder:text-muted-foreground focus:border-primary " +
          (error ? "border-destructive " : "border-border ") +
          (readOnly ? "cursor-default text-muted-foreground" : "")
        }
      />
      {error && <span className="mt-1 block text-xs text-destructive">{error}</span>}
    </label>
  );
}

function SelectField({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: string[];
  onChange: (v: string) => void;
}) {
  return (
    <label className="block">
      <span className="mb-1 block text-sm font-medium">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:border-primary"
      >
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    </label>
  );
}

