import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitPullRequest, Loader2 } from "lucide-react";
import { Button } from "@/components/Button";
import { Card, CardContent } from "@/components/Card";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

type Mode = "smart" | "stored";

interface KindTemplate {
  kind: string;
  label: string;
  mode: Mode;
  body_template: string;
  is_default: boolean;
  updated_by: string | null;
  updated_at: string | null;
}

interface TemplatesState {
  kinds: KindTemplate[];
  placeholders: string[];
  default_template: string;
  repo_template_found: boolean;
}

interface Preview {
  body: string;
  strategy: "repo_template" | "stored" | "default" | "fallback";
  warning: string | null;
}

const STRATEGY_LABEL: Record<Preview["strategy"], string> = {
  repo_template: "Filled from the repo's pull_request_template.md",
  stored: "Your saved template",
  default: "Built-in default template",
  fallback: "Plain fallback (template failed)",
};

const QUERY_KEY = ["admin-pr-templates"];

/**
 * /admin/pr-descriptions — how pull requests opened by the control plane
 * (Data Project Management) are described. Smart mode follows the data-model
 * repo's own PR template; the stored template is the fallback or override.
 */
export function AdminPrDescriptions() {
  const templates = useQuery({
    queryKey: QUERY_KEY,
    queryFn: () => api.get<TemplatesState>("/api/admin/pr-templates"),
  });
  const [active, setActive] = useState<string>("config_change");
  const kinds = templates.data?.kinds ?? [];
  const current = kinds.find((k) => k.kind === active) ?? kinds[0];

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <header>
        <div className="mb-2 inline-flex items-center gap-2 text-primary">
          <GitPullRequest className="h-4 w-4" />
          <span className="text-[12px] font-medium uppercase tracking-[0.08em]">PR descriptions</span>
        </div>
        <h2 className="text-[22px] font-semibold tracking-[-0.03em]">Pull requests opened by the control plane</h2>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-muted-foreground">
          Data Project Management opens pull requests in the data-model repo. In <strong>smart</strong> mode
          the description follows the repo's own <code>.github/pull_request_template.md</code>: the summary is
          filled in and the matching "type of change" box is ticked, so PR validation keeps passing when the
          repo template changes. The template below is used when the repo has no template, nothing in it
          matches, or you choose <strong>stored</strong> mode.
        </p>
        {templates.data && (
          <p className="mt-2 text-xs text-muted-foreground">
            Repo PR template: {templates.data.repo_template_found ? "found" : "not found — the stored template is used"}
          </p>
        )}
      </header>

      {templates.isLoading && <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />}
      {templates.isError && (
        <p className="text-sm text-destructive">Could not load PR templates: {(templates.error as Error).message}</p>
      )}

      {current && templates.data && (
        <>
          <div role="tablist" className="flex flex-wrap gap-2">
            {kinds.map((k) => (
              <button
                key={k.kind}
                role="tab"
                aria-selected={k.kind === current.kind}
                onClick={() => setActive(k.kind)}
                className={cn(
                  "rounded-md border px-3 py-1.5 text-sm",
                  k.kind === current.kind ? "border-primary bg-primary/10 text-primary" : "border-border hover:bg-muted",
                )}
              >
                {k.label}
                {!k.is_default && <span className="ml-1.5 text-xs text-muted-foreground">(customised)</span>}
              </button>
            ))}
          </div>
          <KindEditor key={current.kind} template={current} placeholders={templates.data.placeholders} />
        </>
      )}
    </div>
  );
}

function KindEditor({ template, placeholders }: { template: KindTemplate; placeholders: string[] }) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<Mode>(template.mode);
  const [body, setBody] = useState(template.body_template);
  const dirty = mode !== template.mode || body !== template.body_template;

  useEffect(() => {
    setMode(template.mode);
    setBody(template.body_template);
  }, [template]);

  const preview = useMutation({
    mutationFn: () =>
      api.post<Preview>("/api/admin/pr-templates/preview", { kind: template.kind, mode, body_template: body }),
    onError: (err: Error) => toast.error(`Preview failed: ${err.message}`),
  });

  const save = useMutation({
    mutationFn: () => api.put(`/api/admin/pr-templates/${template.kind}`, { mode, body_template: body }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
      toast.success(`${template.label} PR description saved`);
    },
    onError: (err: Error) => toast.error(`Save failed: ${err.message}`),
  });

  const reset = useMutation({
    mutationFn: () => api.del(`/api/admin/pr-templates/${template.kind}`),
    onSuccess: async () => {
      preview.reset();
      await queryClient.invalidateQueries({ queryKey: QUERY_KEY });
      toast.success(`${template.label} PR description reset to default`);
    },
    onError: (err: Error) => toast.error(`Reset failed: ${err.message}`),
  });

  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Mode</legend>
          <label className="flex items-start gap-2 text-sm">
            <input type="radio" name="mode" checked={mode === "smart"} onChange={() => setMode("smart")} className="mt-1" />
            <span>
              <strong>Smart</strong> — follow the repo's PR template; use the template below only as a fallback.
            </span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input type="radio" name="mode" checked={mode === "stored"} onChange={() => setMode("stored")} className="mt-1" />
            <span>
              <strong>Stored</strong> — always use the template below.
            </span>
          </label>
        </fieldset>

        <div className="space-y-1.5">
          <label htmlFor="pr-template" className="text-sm font-medium">
            Template
          </label>
          <textarea
            id="pr-template"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            spellCheck={false}
            rows={18}
            className="w-full rounded-md border border-border bg-background p-3 font-mono text-xs leading-relaxed focus:outline-none focus:ring-2 focus:ring-primary/40"
          />
          <p className="text-xs text-muted-foreground">
            Placeholders: {placeholders.map((p) => `{${p}}`).join(", ")}. In the built-in default the matching
            "type of change" box is ticked automatically.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => save.mutate()} disabled={!dirty || save.isPending || !body.trim()}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
          <Button variant="outline" onClick={() => preview.mutate()} disabled={preview.isPending}>
            {preview.isPending ? "Rendering…" : "Preview"}
          </Button>
          <Button variant="ghost" onClick={() => reset.mutate()} disabled={template.is_default || reset.isPending}>
            Reset to default
          </Button>
          {template.updated_by && (
            <span className="text-xs text-muted-foreground">
              Last saved by {template.updated_by}
              {template.updated_at ? ` · ${new Date(template.updated_at).toLocaleString()}` : ""}
            </span>
          )}
        </div>

        {preview.data && (
          <div className="space-y-1.5">
            <p className="text-xs text-muted-foreground">
              Preview with sample values · {STRATEGY_LABEL[preview.data.strategy]}
              {dirty ? " · unsaved changes" : ""}
            </p>
            {preview.data.warning && <p className="text-xs text-destructive">{preview.data.warning}</p>}
            <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-md border border-border bg-muted/40 p-3 text-xs">
              {preview.data.body}
            </pre>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
