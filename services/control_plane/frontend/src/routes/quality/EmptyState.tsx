import { Link } from "react-router-dom";
import { Database, BookOpen, Plus } from "lucide-react";
import { Button } from "@/components/Button";

/**
 * Shown when /api/f2dq/projects returns an empty list.
 * Tells the user what Data Quality is for and routes them to the dbt
 * project init flow as the primary CTA.
 */
export function EmptyState() {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center gap-4 rounded-lg border border-dashed border-border bg-card/40 px-6 py-12 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Database className="h-6 w-6" />
      </div>
      <div className="space-y-1.5">
        <h2 className="text-base font-semibold tracking-tight">
          No quality projects yet
        </h2>
        <p className="text-sm text-muted-foreground">
          Connect a dbt project to start tracking freshness, volume, and
          anomalies with f2dq. Only projects under{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            /data/projects
          </code>{" "}
          with{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            DATA_QUALITY: &apos;True&apos;
          </code>{" "}
          in{" "}
          <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">
            dbt_airflow_variables.yml
          </code>{" "}
          appear here. Artefacts are produced by CI/CD or Run now — not on
          list.
        </p>
      </div>
      <div className="flex flex-col items-center gap-2 pt-1">
        <Button asChild>
          <Link to="/dbt/init">
            <Plus className="mr-1.5 h-4 w-4" />
            Initialize dbt project
          </Link>
        </Button>
        <a
          href="/docs/quality"
          className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
        >
          <BookOpen className="h-3 w-3" />
          Read the docs
        </a>
      </div>
    </div>
  );
}
