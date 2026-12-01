/**
 * dbt Project Management — API surface + React Query hooks.
 *
 * Endpoints (``/api/dbt/manage``):
 *   GET    /projects                         enriched project cards
 *   GET    /projects/{name}/summary          info block + DAGs + files
 *   GET    /projects/{name}/files/{file_id}  raw + parsed (secrets MASKED)
 *   PUT    /projects/{name}/files/{file_id}  stage draft {patches}|{raw}
 *   GET    /projects/{name}/drafts           staged edits + unified diffs
 *   DELETE /projects/{name}/drafts/{file_id}
 *   POST   /projects/{name}/validate         yamllint findings
 *   POST   /projects/{name}/publish          cfg/* branch + PR
 *   POST   /projects/{name}/rename           copy + 3-part rename
 *   GET    /projects/{name}/changes          audit-log rows
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

export interface DbtProjectCard {
  project_name: string;
  path: string;
  owner: string | null;
  level: string | null;
  created_at: string | null;
  last_modified: string | null;
  features: Record<string, boolean>;
  counts: {
    models: number;
    seeds: number;
    snapshots: number;
    sources: number;
    tests: number;
  } | null;
  last_commit: { sha: string; date: string; author: string; subject: string } | null;
}

export interface InfoRow {
  parameter: string;
  value: string | number | string[] | null;
  link?: boolean;
}

export interface DagRow {
  key: string;
  dag_id: string | null;
  description: string | null;
  schedule: string | null;
  tags: string[] | null;
  dbt_tags: string[] | null;
  flags: Record<string, string | null>;
}

export type FormId =
  | "params"
  | "dags"
  | "dbt_project"
  | "bouncer"
  | "packages"
  | "profiles"
  | "yamllint"
  | "sqlfluff";

export interface FileInventoryItem {
  file_id: string;
  filename: string;
  present: boolean;
  kind: "yaml" | "ini";
  description: string;
  has_secrets: boolean;
  form: FormId | null;
  sha: string | null;
}

export interface ProjectSummary {
  project_name: string;
  path: string;
  owner: string | null;
  level: string | null;
  features: Record<string, boolean>;
  counts: DbtProjectCard["counts"];
  created_at: string | null;
  last_modified: string | null;
  last_commit: DbtProjectCard["last_commit"];
  info: InfoRow[];
  dags: DagRow[];
  files: FileInventoryItem[];
}

export interface SecretMarker {
  path: (string | number)[];
  masked: boolean;
}

export interface ConfigFileView {
  file_id: string;
  filename: string;
  present: boolean;
  kind: "yaml" | "ini";
  description: string;
  raw: string | null;
  parsed: Record<string, unknown> | null;
  sha: string | null;
  has_secrets: boolean;
  secrets: SecretMarker[];
  raw_is_masked: boolean;
  editable: boolean;
  form: FormId | null;
}

/** One ruamel-style patch: ``value: null`` removes the key. */
export interface Patch {
  path: (string | number)[];
  value: unknown;
}

/**
 * Tri-state credential op — replacement values are write-only and never
 * appear in diffs / audit artefacts (masked server-side).
 */
export interface SecretOp {
  path: (string | number)[];
  action: "keep" | "replace" | "clear";
  value?: unknown;
}

export interface StageBody {
  patches?: Patch[];
  secrets?: SecretOp[];
  raw?: string;
  base_sha?: string | null;
}

export interface Draft {
  file_id: string;
  filename: string;
  base_sha: string;
  mode: "patches" | "raw";
  updated_at: number;
  diff: string[];
  stale: boolean;
}

export interface ValidationFinding {
  file: string;
  loc: string;
  level: string;
  rule: string;
  message: string;
}

export interface ValidationResult {
  file: string;
  ok: boolean;
  findings: ValidationFinding[];
  error_count: number;
  warning_count: number;
}

export interface FileValidationSummary {
  present: boolean;
  status: "clean" | "warnings" | "error" | "missing";
  errors: number;
  warnings: number;
  findings?: ValidationFinding[];
}

export interface ValidationSummary {
  project_name: string;
  status: "clean" | "warnings" | "error";
  errors: number;
  warnings: number;
  files: Record<string, FileValidationSummary>;
}

export interface StageResult {
  file_id: string;
  filename: string;
  base_sha: string;
  mode: "patches" | "raw";
  diff: string[];
  changed: boolean;
}

export interface PublishResult {
  published: boolean;
  project_name?: string;
  branch: string;
  branch_url: string | null;
  sha: string | null;
  pr: { created: boolean; url: string | null; number: number | null; provider: string; error: string | null } | null;
  files?: string[];
  warnings: string[];
  note?: string;
}

export interface RenameResult {
  status: string;
  project_name: string;
  new_name: string;
  new_path: string;
  keep_original: boolean;
  changed_files: string[];
  branch_name: string;
  branch_url: string | null;
  pr: PublishResult["pr"];
  warnings: string[];
  note: string;
}

export interface ChangeRow {
  at: string | null;
  actor: string | null;
  method: string;
  path: string;
  status_code: number;
}

const base = "/api/dbt/manage";

/* ------------------------------------------------------------------ */
/* queries                                                             */
/* ------------------------------------------------------------------ */

export function useProjectList() {
  return useQuery({
    queryKey: ["dbt-manage", "projects"],
    queryFn: () => api.get<DbtProjectCard[]>(`${base}/projects`),
  });
}

export function useRepoRefresh() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ status: string }>(`${base}/repository/refresh`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dbt-manage", "projects"] }),
  });
}

export function useRunProject(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ status: string; dag_id: string }>(`${base}/projects/${name}/run`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dbt-manage", "changes", name] }),
  });
}

export function useRefreshSchema(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<Record<string, unknown>>(`${base}/projects/${name}/refresh-schema`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dbt-manage", "changes", name] }),
  });
}

export function useProjectSummary(name: string | null) {
  return useQuery({
    queryKey: ["dbt-manage", "summary", name],
    queryFn: () => api.get<ProjectSummary>(`${base}/projects/${name}/summary`),
    enabled: !!name,
  });
}

export function useProjectChanges(name: string | null) {
  return useQuery({
    queryKey: ["dbt-manage", "changes", name],
    queryFn: () =>
      api.get<{ changes: ChangeRow[] }>(`${base}/projects/${name}/changes?limit=15`),
    enabled: !!name,
  });
}

export function useConfigFile(name: string | null, fileId: string | null) {
  return useQuery({
    queryKey: ["dbt-manage", "file", name, fileId],
    queryFn: () => api.get<ConfigFileView>(`${base}/projects/${name}/files/${fileId}`),
    enabled: !!name && !!fileId,
  });
}

export function useDrafts(name: string | null) {
  return useQuery({
    queryKey: ["dbt-manage", "drafts", name],
    queryFn: () => api.get<{ drafts: Draft[] }>(`${base}/projects/${name}/drafts`),
    enabled: !!name,
  });
}

/* ------------------------------------------------------------------ */
/* mutations                                                           */
/* ------------------------------------------------------------------ */

export function useStageEdit(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ fileId, body }: { fileId: string; body: StageBody }) =>
      api.put<StageResult>(`${base}/projects/${name}/files/${fileId}`, body),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ["dbt-manage", "drafts", name] });
      qc.invalidateQueries({ queryKey: ["dbt-manage", "file", name, vars.fileId] });
    },
  });
}

export function useValidationSummary(name: string | null) {
  return useQuery({
    queryKey: ["dbt-manage", "validation", name],
    queryFn: () => api.get<ValidationSummary>(`${base}/projects/${name}/validation-summary`),
    enabled: !!name,
    staleTime: 60_000,
  });
}

export function useValidationSummaries() {
  return useQuery({
    queryKey: ["dbt-manage", "validation-batch"],
    queryFn: () =>
      api.get<{ projects: Record<string, ValidationSummary> }>(`${base}/projects/validation-summary`),
    staleTime: 60_000,
  });
}

export function useDiscardDraft(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (fileId: string) => api.del<{ discarded: boolean }>(`${base}/projects/${name}/drafts/${fileId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dbt-manage", "drafts", name] });
    },
  });
}

export function useValidateFile(name: string) {
  return useMutation({
    mutationFn: (fileId: string) =>
      api.post<ValidationResult>(`${base}/projects/${name}/validate`, { file_id: fileId }),
  });
}

export function usePublish(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { branch: string; message: string; create_pr: boolean }) =>
      api.post<PublishResult>(`${base}/projects/${name}/publish`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dbt-manage", "drafts", name] });
      qc.invalidateQueries({ queryKey: ["dbt-manage", "summary", name] });
    },
  });
}

export function useRenameProject(name: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { new_name: string; keep_original: boolean; create_pr: boolean }) =>
      api.post<RenameResult>(`${base}/projects/${name}/rename`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dbt-manage"] });
    },
  });
}
