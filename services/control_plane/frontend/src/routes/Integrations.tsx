import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";

interface IframeSpec {
  path: string;
  title: string;
  group: string;
  base_url: string;
}

export function Integrations() {
  const specs = useQuery({
    queryKey: ["iframe-specs"],
    queryFn: () => api.get<IframeSpec[]>("/api/iframes/specs"),
  });

  return (
    <div className="space-y-6 p-6">
      <header>
        <h1 className="text-xl font-semibold tracking-tight">Integrations</h1>
        <p className="text-sm text-muted-foreground">
          Platforms that this control plane embeds via iframe.
        </p>
      </header>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
        {specs.data?.map((s) => (
          <Card key={s.path}>
            <CardHeader>
              <div>
                <CardTitle>
                  <Link to={s.path} className="hover:underline">
                    {s.title}
                  </Link>
                </CardTitle>
                <p className="mt-1 text-xs text-muted-foreground font-mono">
                  {s.base_url}
                </p>
              </div>
              <Badge tone="info">{s.group}</Badge>
            </CardHeader>
            <CardContent>
              <Link
                to={s.path}
                className="text-sm font-medium text-primary hover:underline"
              >
                Open →
              </Link>
            </CardContent>
          </Card>
        ))}
        {specs.isLoading && (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )}
      </div>
    </div>
  );
}
