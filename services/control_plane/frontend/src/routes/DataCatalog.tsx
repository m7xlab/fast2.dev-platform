import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Routes, Route, Link, useParams } from "react-router-dom";
import { Button } from "@/components/Button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import { formatDateShort } from "@/lib/utils";

interface CatalogProject {
  id: number;
  name: string;
  description?: string;
  online: boolean;
  updated_at?: string;
}

export function DataCatalog() {
  const projects = useQuery({
    queryKey: ["catalog-projects"],
    queryFn: () => api.get<CatalogProject[]>("/api/catalog/projects"),
    refetchInterval: 30_000,
  });
  const build = useMutation({
    mutationFn: (id: string) =>
      api.post<{ status: string }>(`/api/catalog/projects/${id}/build`),
  });
  const qc = useQueryClient();

  return (
    <Routes>
      <Route
        index
        element={
          <div className="space-y-4">
            <header className="flex items-center justify-between">
              <div>
                <h1 className="text-xl font-semibold tracking-tight">Data Catalog</h1>
                <p className="text-sm text-muted-foreground">
                  dbt-powered catalog with column lineage and ERD.
                </p>
              </div>
            </header>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
              {projects.data?.map((p) => (
                <Card key={p.id}>
                  <CardHeader>
                    <div>
                      <CardTitle>
                        <Link
                          to={`/data-catalog/${p.id}`}
                          className="hover:underline"
                        >
                          {p.name}
                        </Link>
                      </CardTitle>
                      <p className="mt-1 text-xs text-muted-foreground">
                        {p.description || "—"}
                      </p>
                    </div>
                    <Badge tone={p.online ? "success" : "neutral"}>
                      {p.online ? "online" : "offline"}
                    </Badge>
                  </CardHeader>
                  <CardContent className="flex items-center justify-between">
                    <span className="text-xs text-muted-foreground">
                      {p.updated_at ? `Updated ${formatDateShort(p.updated_at)}` : ""}
                    </span>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={build.isPending}
                      onClick={() => {
                        build.mutate(String(p.id), {
                          onSettled: () => qc.invalidateQueries({ queryKey: ["catalog-projects"] }),
                        });
                      }}
                    >
                      Build
                    </Button>
                  </CardContent>
                </Card>
              ))}
              {projects.isLoading && (
                <p className="text-sm text-muted-foreground">Loading…</p>
              )}
            </div>
          </div>
        }
      />
      <Route path=":id" element={<CatalogDetail />} />
    </Routes>
  );
}

function CatalogDetail() {
  const { id = "" } = useParams();
  const lineage = useQuery({
    queryKey: ["catalog-lineage", id],
    queryFn: () => api.get<{ nodes: unknown[]; edges: unknown[] }>(`/api/catalog/projects/${id}/lineage`),
    enabled: Boolean(id),
  });
  const erd = useQuery({
    queryKey: ["catalog-erd", id],
    queryFn: () => api.get<{ tables: unknown[] }>(`/api/catalog/projects/${id}/erd`),
    enabled: Boolean(id),
  });
  return (
    <div className="space-y-6 p-6">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold tracking-tight">Project #{id}</h1>
        <Button asChild variant="outline" size="sm">
          <Link to="/data-catalog">Back</Link>
        </Button>
      </header>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Column-level lineage</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="overflow-auto text-xs text-muted-foreground">
              {JSON.stringify(lineage.data ?? lineage.isLoading, null, 2)}
            </pre>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>ERD</CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="overflow-auto text-xs text-muted-foreground">
              {JSON.stringify(erd.data ?? erd.isLoading, null, 2)}
            </pre>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
