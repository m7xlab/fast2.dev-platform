import { useQuery, useMutation } from "@tanstack/react-query";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/Card";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { api } from "@/lib/api";
import { formatDateShort } from "@/lib/utils";

interface Alert {
  id: string;
  project: string;
  table: string;
  severity: "warning" | "critical";
  metric: string;
  detected_at: string;
}

interface Run {
  id: string;
  project: string;
  status: "success" | "failed" | "running";
  started_at: string;
  duration_s?: number;
}

export function DataQuality() {
  const alerts = useQuery({
    queryKey: ["quality-alerts"],
    queryFn: () => api.get<Alert[]>("/api/quality/alerts"),
    refetchInterval: 30_000,
  });
  const runs = useQuery({
    queryKey: ["quality-runs"],
    queryFn: () => api.get<Run[]>("/api/quality/runs"),
    refetchInterval: 30_000,
  });
  const trigger = useMutation({
    mutationFn: (project: string) =>
      api.post<{ status: string }>(`/api/quality/projects/${project}/run`),
  });

  return (
    <div className="space-y-6 p-6">
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Data Quality</h1>
          <p className="text-sm text-muted-foreground">
            Freshness, volume and anomaly checks.
          </p>
        </div>
        <Button
          size="sm"
          disabled={trigger.isPending}
          onClick={() => trigger.mutate("default")}
        >
          Trigger run
        </Button>
      </header>

      <Card>
        <CardHeader>
          <CardTitle>Alerts</CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs uppercase text-muted-foreground">
              <tr>
                <th className="text-left py-2">Severity</th>
                <th className="text-left py-2">Project</th>
                <th className="text-left py-2">Table</th>
                <th className="text-left py-2">Metric</th>
                <th className="text-left py-2">Detected</th>
              </tr>
            </thead>
            <tbody>
              {alerts.data?.map((a) => (
                <tr key={a.id} className="border-t border-border">
                  <td className="py-2">
                    <Badge tone={a.severity === "critical" ? "destructive" : "warning"}>
                      {a.severity}
                    </Badge>
                  </td>
                  <td className="py-2">{a.project}</td>
                  <td className="py-2 font-mono text-xs">{a.table}</td>
                  <td className="py-2">{a.metric}</td>
                  <td className="py-2 text-muted-foreground">
                    {formatDateShort(a.detected_at)}
                  </td>
                </tr>
              ))}
              {alerts.isLoading && (
                <tr><td colSpan={5} className="py-2 text-muted-foreground">Loading…</td></tr>
              )}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Recent runs</CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs uppercase text-muted-foreground">
              <tr>
                <th className="text-left py-2">Status</th>
                <th className="text-left py-2">Project</th>
                <th className="text-left py-2">Started</th>
                <th className="text-left py-2">Duration</th>
              </tr>
            </thead>
            <tbody>
              {runs.data?.map((r) => (
                <tr key={r.id} className="border-t border-border">
                  <td className="py-2">
                    <Badge
                      tone={
                        r.status === "failed"
                          ? "destructive"
                          : r.status === "running"
                          ? "info"
                          : "success"
                      }
                    >
                      {r.status}
                    </Badge>
                  </td>
                  <td className="py-2">{r.project}</td>
                  <td className="py-2 text-muted-foreground">{formatDateShort(r.started_at)}</td>
                  <td className="py-2 tabular-nums">
                    {r.duration_s ? `${r.duration_s}s` : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
