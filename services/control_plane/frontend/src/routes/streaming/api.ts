import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

export interface SourceType {
  key: string;
  label: string;
  default_port: number;
  has_schema: boolean;
  default_schema: string | null;
  requirements: string[];
}

export interface WriteMode {
  key: string;
  label: string;
  hint: string;
}

export interface SinkInfo {
  key: string;
  label: string;
  project: string;
  project_label?: string;
  dataset_label?: string;
  default_dataset: string;
  write_modes: WriteMode[];
}

export interface EngineInfo {
  reachable: boolean;
  version?: string;
  workers?: string;
  running_jobs?: string;
  failed_jobs?: string;
  error?: string;
}

export interface StreamingConfig {
  warehouse: string;
  ui_url: string | null;
  engine: EngineInfo;
  sources: SourceType[];
  sink: SinkInfo | null;
  startup_modes: string[];
}

export interface PipelineStatus {
  state: string;
  created?: string | null;
  finished?: string | null;
  error?: string | null;
  rows_read?: string | null;
  rows_written?: string | null;
}

export interface Pipeline {
  name: string;
  description: string | null;
  source_type: string;
  source: { host: string; port: number; database: string; tables: string[]; startup_mode: string };
  sink_type: string;
  sink: { project: string; dataset: string; table_prefix: string; write_mode: string; dataset_per_schema?: boolean };
  job_id: string | null;
  desired_state: string;
  last_error: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  status?: PipelineStatus;
  start_error?: string | null;
}

export interface PipelineInput {
  name: string;
  description?: string;
  source_type: string;
  source: Record<string, unknown>;
  sink: Record<string, unknown>;
  credentials: { username: string; password: string };
  start: boolean;
}

const KEY = ["streaming"];

export function useStreamingConfig() {
  return useQuery({
    queryKey: [...KEY, "config"],
    queryFn: () => api.get<StreamingConfig>("/api/streaming/config"),
    staleTime: 30_000,
    retry: false,
  });
}

export function usePipelines() {
  return useQuery({
    queryKey: [...KEY, "pipelines"],
    queryFn: fetchPipelines,
    refetchInterval: (query) =>
      query.state.data?.pipelines.some((p) => p.desired_state === "starting") ? 4_000 : 15_000,
    retry: false,
  });
}

export function usePipelineActions() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  return {
    create: useMutation({
      mutationFn: (body: PipelineInput) => api.post<Pipeline>("/api/streaming/pipelines", body),
      onSettled: refresh,
    }),
    start: useMutation({
      mutationFn: (name: string) => api.post<Pipeline>(`/api/streaming/pipelines/${name}/start`),
      onSettled: refresh,
    }),
    stop: useMutation({
      mutationFn: (arg: string | { name: string; force: boolean }) => {
        const { name, force } = typeof arg === "string" ? { name: arg, force: false } : arg;
        return api.post<Pipeline>(`/api/streaming/pipelines/${name}/stop${force ? "?force=true" : ""}`);
      },
      onSettled: refresh,
    }),
    remove: useMutation({
      mutationFn: (name: string) => api.del<{ deleted: string }>(`/api/streaming/pipelines/${name}`),
      onSettled: refresh,
    }),
  };
}

export function withTimeout<T>(promise: Promise<T>, seconds: number, what: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error(`${what} did not answer within ${seconds} seconds`)),
      seconds * 1000,
    );
    promise.then(
      (v) => {
        clearTimeout(timer);
        resolve(v);
      },
      (e) => {
        clearTimeout(timer);
        reject(e);
      },
    );
  });
}

export interface SourceTable {
  schema: string;
  table: string;
  name: string;
  blocked: string | null;
}

export function discoverTables(body: Pick<PipelineInput, "source_type" | "source" | "credentials">) {
  return api.post<{ tables: SourceTable[] }>("/api/streaming/discover-tables", body);
}

export interface ConnectionCheck {
  key: string;
  label: string;
  status: "ok" | "warn" | "fail";
  detail: string;
}

export function testConnection(body: Pick<PipelineInput, "source_type" | "source" | "credentials">) {
  return api.post<{ ok: boolean; checks: ConnectionCheck[] }>("/api/streaming/test-connection", body);
}

export function fetchPipelines() {
  return api.get<{ pipelines: Pipeline[] }>("/api/streaming/pipelines");
}

export function errorText(err: unknown): string {
  const body = (err as { body?: { detail?: unknown } })?.body;
  if (body && typeof body.detail === "string") return body.detail;
  return err instanceof Error ? err.message : "Request failed";
}
