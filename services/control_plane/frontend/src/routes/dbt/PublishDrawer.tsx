/**
 * PublishDrawer — diff preview → validate → commit message + branch →
 * publish (one commit on a ``cfg/<project>_<ts>`` branch + PR).
 *
 * Merging the PR triggers the Argo pipeline and the control-plane CI
 * sync (f2dc / f2dq regeneration) — called out in the success state.
 */
import { useEffect, useState } from "react";
import { CheckCircle2, GitPullRequest, Loader2, X } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { DiffView } from "@/components/DiffView";
import { toast } from "@/components/Toast";
import { useDiscardDraft, useDrafts, usePublish, useValidateFile, type ValidationResult } from "./api";

interface Props {
  project: string;
  open: boolean;
  onClose: () => void;
}

export function PublishDrawer({ project, open, onClose }: Props) {
  const drafts = useDrafts(open ? project : null);
  const discard = useDiscardDraft(project);
  const publish = usePublish(project);
  const validate = useValidateFile(project);
  const [branch, setBranch] = useState("");
  const [message, setMessage] = useState("");
  const [checks, setChecks] = useState<Record<string, ValidationResult>>({});

  const items = drafts.data?.drafts ?? [];

  useEffect(() => {
    if (open && !branch) {
      setBranch(`cfg/${project}_${Date.now().toString().slice(-8)}`);
      setMessage(`config: update ${project} project parameters`);
    }
  }, [open, project, branch]);

  if (!open) return null;

  const runValidate = async (fileId: string) => {
    try {
      const result = await validate.mutateAsync(fileId);
      setChecks((c) => ({ ...c, [fileId]: result }));
    } catch {
      toast.error("Validation failed to run");
    }
  };

  const doPublish = async () => {
    try {
      const result = await publish.mutateAsync({
        branch: branch.trim(),
        message: message.trim(),
        create_pr: true,
      });
      if (result.published) toast.success(`Published as ${result.branch}`);
      else toast.error(result.warnings.join("; ") || "Publish failed");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Publish failed");
    }
  };

  const done = publish.isSuccess && publish.data?.published;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40" onClick={onClose}>
      <aside
        className="flex h-full w-full max-w-2xl flex-col border-l border-border bg-card shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center justify-between border-b border-border px-5 py-4">
          <div>
            <h3 className="text-base font-semibold text-foreground">Publish configuration</h3>
            <p className="text-xs text-muted-foreground">
              One commit on a new branch + pull request — never direct to main
            </p>
          </div>
          <Button variant="ghost" size="icon" onClick={onClose} title="Close">
            <X className="h-4 w-4" />
          </Button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {done ? (
            <div className="flex flex-col gap-4">
              <div className="flex items-center gap-2 rounded-md border border-success/40 bg-success/10 px-3 py-2 text-sm text-success">
                <CheckCircle2 className="h-4 w-4" />
                Published as {publish.data!.branch}
              </div>
              <div className="flex flex-col gap-1 text-sm">
                {publish.data!.branch_url && (
                  <a className="text-info underline" href={publish.data!.branch_url!} target="_blank" rel="noreferrer">
                    View branch {publish.data!.branch}
                  </a>
                )}
                {publish.data!.pr?.url ? (
                  <a className="text-info underline" href={publish.data!.pr.url} target="_blank" rel="noreferrer">
                    <GitPullRequest className="mr-1 inline h-3.5 w-3.5" />
                    Open pull request #{publish.data!.pr.number}
                  </a>
                ) : (
                  <span className="text-warning">
                    {publish.data!.pr?.error || "PR not created — the branch was pushed; open the PR manually."}
                  </span>
                )}
              </div>
              <div className="rounded-md border border-border/60 bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
                {publish.data!.note || "Merging the PR triggers CI → f2dc/f2dq regeneration."}
              </div>
              {publish.data!.warnings?.length > 0 && (
                <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
                  {publish.data!.warnings.join("; ")}
                </div>
              )}
            </div>
          ) : (
            <div className="flex flex-col gap-4">
              {items.length === 0 && (
                <div className="rounded-md border border-border bg-muted/20 px-3 py-6 text-center text-sm text-muted-foreground">
                  No staged changes yet. Stage edits from the Configuration tab first.
                </div>
              )}
              {items.map((draft) => (
                <div key={draft.file_id} className="rounded-lg border border-border">
                  <div className="flex items-center justify-between border-b border-border/60 px-3 py-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs text-foreground">{draft.filename}</span>
                      {draft.stale && <Badge tone="warning">stale</Badge>}
                      {!checks[draft.file_id]?.ok && checks[draft.file_id] && (
                        <Badge tone="destructive">
                          {checks[draft.file_id].error_count} error(s)
                        </Badge>
                      )}
                      {checks[draft.file_id]?.ok && <Badge tone="success">valid</Badge>}
                    </div>
                    <div className="flex items-center gap-1">
                      <Button variant="outline" size="sm" onClick={() => runValidate(draft.file_id)}>
                        {validate.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : "Validate"}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => discard.mutate(draft.file_id)}
                      >
                        Discard
                      </Button>
                    </div>
                  </div>
                  <div className="p-3">
                    <DiffView diff={draft.diff} compact />
                    {checks[draft.file_id] && checks[draft.file_id].findings.length > 0 && (
                      <div className="mt-2 flex flex-col gap-1">
                        {checks[draft.file_id].findings.map((f, i) => (
                          <div
                            key={i}
                            className="rounded border border-border/60 px-2 py-1 text-xs text-muted-foreground"
                          >
                            <span className="font-mono">{f.loc}</span> · {f.level} · {f.rule}: {f.message}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ))}

              {items.length > 0 && (
                <div className="flex flex-col gap-3 rounded-lg border border-border p-3">
                  <label className="block">
                    <span className="mb-1 block text-xs font-medium text-muted-foreground">Branch</span>
                    <input
                      value={branch}
                      spellCheck={false}
                      onChange={(e) => setBranch(e.target.value)}
                      className="w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    />
                  </label>
                  <label className="block">
                    <span className="mb-1 block text-xs font-medium text-muted-foreground">Commit message</span>
                    <input
                      value={message}
                      onChange={(e) => setMessage(e.target.value)}
                      className="w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    />
                  </label>
                </div>
              )}
            </div>
          )}
        </div>

        <footer className="flex items-center justify-between border-t border-border px-5 py-3">
          <span className="text-xs text-muted-foreground">
            {items.length} staged file(s)
          </span>
          <div className="flex gap-2">
            <Button variant="outline" onClick={onClose}>
              {done ? "Close" : "Cancel"}
            </Button>
            {!done && (
              <Button
                onClick={doPublish}
                disabled={items.length === 0 || publish.isPending || !branch.trim() || !message.trim()}
              >
                {publish.isPending ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : null}
                Publish → branch + PR
              </Button>
            )}
          </div>
        </footer>
      </aside>
    </div>
  );
}
