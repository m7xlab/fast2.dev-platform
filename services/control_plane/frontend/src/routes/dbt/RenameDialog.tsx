/**
 * RenameDialog — copy + 3-part rename (folder, dbt_project.yml name,
 * profiles.yml profile name) with a "keep original as copy" checkbox.
 *
 * Landed as a cfg/… branch + PR — the rename takes effect on merge.
 */
import { useState } from "react";
import { AlertTriangle, Loader2, X } from "lucide-react";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import { useRenameProject, type RenameResult } from "./api";

interface Props {
  project: string;
  open: boolean;
  onClose: () => void;
}

const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_\-]{0,254}$/;

export function RenameDialog({ project, open, onClose }: Props) {
  const rename = useRenameProject(project);
  const [newName, setNewName] = useState("");
  const [keepOriginal, setKeepOriginal] = useState(false);
  const [result, setResult] = useState<RenameResult | null>(null);

  if (!open) return null;

  const valid = NAME_RE.test(newName) && newName !== project;

  const submit = async () => {
    try {
      const res = await rename.mutateAsync({
        new_name: newName.trim(),
        keep_original: keepOriginal,
        create_pr: true,
      });
      setResult(res);
      toast.success(`Rename staged as ${res.branch_name}`);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Rename failed");
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={onClose}>
      <div
        className="w-full max-w-md rounded-lg border border-border bg-card p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between">
          <div>
            <h3 className="text-base font-semibold text-foreground">Rename project</h3>
            <p className="text-xs text-muted-foreground">
              Renames the folder, <span className="font-mono">dbt_project.yml</span> name and the{" "}
              <span className="font-mono">profiles.yml</span> profile name
            </p>
          </div>
          <Button variant="ghost" size="icon" onClick={onClose} title="Close">
            <X className="h-4 w-4" />
          </Button>
        </div>

        {result ? (
          <div className="mt-4 flex flex-col gap-3">
            <div className="rounded-md border border-success/40 bg-success/10 px-3 py-2 text-sm text-success">
              Rename pushed as {result.branch_name}
            </div>
            <div className="flex flex-col gap-1 text-sm">
              {result.branch_url && (
                <a className="text-info underline" href={result.branch_url} target="_blank" rel="noreferrer">
                  View branch
                </a>
              )}
              {result.pr?.url && (
                <a className="text-info underline" href={result.pr.url} target="_blank" rel="noreferrer">
                  Open pull request #{result.pr.number}
                </a>
              )}
            </div>
            <p className="text-xs text-muted-foreground">{result.note}</p>
            {result.warnings?.length > 0 && (
              <div className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
                {result.warnings.join("; ")}
              </div>
            )}
            <Button onClick={onClose}>Close</Button>
          </div>
        ) : (
          <div className="mt-4 flex flex-col gap-3">
            <label className="block">
              <span className="mb-1 block text-xs font-medium text-muted-foreground">New project name</span>
              <input
                value={newName}
                autoFocus
                spellCheck={false}
                placeholder={project}
                onChange={(e) => setNewName(e.target.value)}
                className="w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
              {newName && !NAME_RE.test(newName) && (
                <span className="mt-1 block text-xs text-destructive">
                  Letters, digits, underscore and hyphen only (must start with a letter or digit)
                </span>
              )}
            </label>

            <label className="flex items-start gap-2 rounded-md border border-border/60 bg-muted/10 px-3 py-2">
              <input
                type="checkbox"
                checked={keepOriginal}
                onChange={(e) => setKeepOriginal(e.target.checked)}
                className="mt-0.5"
              />
              <span>
                <span className="block text-sm text-foreground">Keep original as copy</span>
                <span className="block text-xs text-muted-foreground">
                  {keepOriginal
                    ? "Both projects remain after the PR merges."
                    : "Move semantics — the original directory is removed by the same change."}
                </span>
              </span>
            </label>

            <div className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                No other files are rewritten — DAG IDs, the Airflow variable key and warehouse
                schemas keep their current names (Phase 2).
              </span>
            </div>

            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={onClose}>
                Cancel
              </Button>
              <Button onClick={submit} disabled={!valid || rename.isPending}>
                {rename.isPending && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
                Rename → branch + PR
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
