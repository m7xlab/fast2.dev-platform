// Thin fetch wrappers around the package-manager JSON API.
export type PackageList = {
  packages: string[];
  previous_requirements: string[];
  last_modified_by: string;
  last_modified_at: string;
};

export type RolloutComponent = {
  kind: string;
  name: string;
  component: string;
  desired: number | null;
  ready: number;
  updated: number;
  available: number;
  complete: boolean;
};

export type RolloutState = {
  components: RolloutComponent[];
  in_progress: boolean;
};

const BASE = "/package-manager/api";

async function post<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const detail = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(detail.detail || `HTTP ${resp.status}`);
  }
  return resp.json() as Promise<T>;
}

async function get<T>(path: string): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, { credentials: "include" });
  if (!resp.ok) {
    const detail = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(detail.detail || `HTTP ${resp.status}`);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  list: () => get<PackageList>("/packages"),
  status: () => get<RolloutState>("/status"),
  generateToken: (operation: string, packageName: string) =>
    post<{ token: string; expires_in: number }>("/generate_token", { operation, package: packageName }),
  add: (pkg: string, token: string) => post<{ success: boolean; message: string }>("/add", { package: pkg, token }),
  remove: (pkg: string, token: string) => post<{ success: boolean; message: string }>("/remove", { package: pkg, token }),
  update: (oldPkg: string, newPkg: string, token: string) =>
    post<{ success: boolean; message: string }>("/update", { old_package: oldPkg, new_package: newPkg, token }),
  rollback: (token: string) => post<{ success: boolean; message: string }>("/rollback", { token }),
};
