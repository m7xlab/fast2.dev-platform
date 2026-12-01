import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Check, Copy, Loader2, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { signOut } from "@/lib/signOut";
import { Button } from "@/components/Button";
import { Card, CardContent } from "@/components/Card";
import { SectionHeader, StatusDot } from "@/components/SectionHeader";

type ServiceState = "ready" | "denied" | "unavailable" | "unknown";

interface HubService {
  key: string;
  label: string;
  description: string;
  state: ServiceState;
  reason: string;
  tools: number;
  identity: "personal" | "shared";
}

interface HubStep {
  title: string;
  code: string;
}

interface HubClient {
  key: string;
  label: string;
  steps: HubStep[];
}

interface GitProvider {
  key: string;
  label: string;
  used: boolean;
  url: string;
  command: string;
  note: string;
}

interface HubPayload {
  enabled: boolean;
  name: string;
  url: string;
  status: {
    state: "ready" | "error" | "disabled" | "reauth_required";
    message: string;
    services: HubService[];
  };
  clients: HubClient[];
  workspace: { path: string };
  git: { configured: string | null; providers: GitProvider[] };
}

const SERVICE_TONE: Record<
  ServiceState,
  "success" | "warning" | "destructive" | "neutral"
> = {
  ready: "success",
  denied: "warning",
  unavailable: "destructive",
  unknown: "neutral",
};

const SERVICE_TEXT: Record<ServiceState, string> = {
  ready: "Ready",
  denied: "No access",
  unavailable: "Not available",
  unknown: "Not checked",
};

function CopyBlock({ code }: { code: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked: the text stays selectable */
    }
  }
  return (
    <div className="flex items-start gap-2 rounded-md border border-border bg-muted/50 p-2">
      <pre className="min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap break-all font-mono text-xs leading-relaxed">
        {code}
      </pre>
      <Button
        variant="ghost"
        size="sm"
        onClick={copy}
        aria-label={copied ? "Copied" : "Copy"}
        title={copied ? "Copied" : "Copy"}
      >
        {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
      </Button>
    </div>
  );
}

export function McpHubTab() {
  const [data, setData] = useState<HubPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [client, setClient] = useState("claude");

  const load = useCallback(async (refresh: boolean) => {
    setLoading(true);
    setFailed(false);
    try {
      setData(
        await api.get<HubPayload>(
          `/api/profile/mcp-hub${refresh ? "?refresh=true" : ""}`,
        ),
      );
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(false);
  }, [load]);

  if (!data) {
    return (
      <Card>
        <CardContent className="px-6 pb-6 flex items-center gap-2 py-6 text-sm text-muted-foreground">
          {loading ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" /> Checking the MCP hub…
            </>
          ) : (
            <>
              Could not load the MCP hub status.
              <Button
                variant="outline"
                size="sm"
                onClick={() => void load(true)}
              >
                Try again
              </Button>
            </>
          )}
        </CardContent>
      </Card>
    );
  }

  if (!data.enabled) {
    return (
      <Card>
        <SectionHeader
          title="MCP Hub"
          description="The MCP hub is not deployed on this platform yet. Ask your platform administrator to enable it."
        />
      </Card>
    );
  }

  const { status } = data;
  const activeClient =
    data.clients.find((c) => c.key === client) ?? data.clients[0];
  const overallTone =
    status.state === "ready"
      ? "success"
      : status.state === "reauth_required"
        ? "warning"
        : "destructive";
  const overallText =
    status.state === "ready"
      ? "Ready"
      : status.state === "reauth_required"
        ? "Sign in again"
        : "Problem";

  return (
    <>
      <Card>
        <SectionHeader
          title="MCP Hub"
          status={<StatusDot tone={overallTone}>{overallText}</StatusDot>}
          description="One connection gives your AI assistant access to every platform service you are allowed to use. It signs in as you, so it can do what you can do and nothing more."
          action={
            <Button
              variant="outline"
              size="sm"
              onClick={() => void load(true)}
              disabled={loading}
              aria-label="Refresh status"
            >
              <RefreshCw
                className={
                  "mr-1.5 h-3.5 w-3.5" + (loading ? " animate-spin" : "")
                }
              />
              Refresh
            </Button>
          }
        />
        <CardContent className="px-6 pb-6 space-y-4 text-sm">
          <p
            className={
              status.state === "ready"
                ? "text-muted-foreground"
                : "text-foreground"
            }
          >
            {failed
              ? "Could not refresh the status. Showing the last result."
              : status.message}
          </p>
          {status.state === "reauth_required" && (
            <Button variant="outline" size="sm" onClick={() => void signOut()}>
              Sign out now
            </Button>
          )}
          <ul className="divide-y divide-border rounded-md border border-border">
            {status.services.map((s) => (
              <li
                key={s.key}
                className="flex items-start justify-between gap-3 px-4 py-3"
              >
                <div className="min-w-0">
                  <div className="font-medium">{s.label}</div>
                  <div className="text-xs text-muted-foreground">
                    {s.state === "ready" || s.state === "unknown"
                      ? s.description
                      : s.reason}
                  </div>
                </div>
                <StatusDot tone={SERVICE_TONE[s.state]} className="mt-0.5">
                  {SERVICE_TEXT[s.state]}
                </StatusDot>
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>

      <Card>
        <SectionHeader
          title="In your workspace"
          description="The workspace is connected to the hub already. Open a terminal there, start your assistant and ask it something, for example “list my dbt projects”."
        />
        <CardContent className="px-6 pb-6">
          <Button variant="outline" size="sm" asChild>
            <Link to={data.workspace.path}>Open workspace</Link>
          </Button>
        </CardContent>
      </Card>

      <Card>
        <SectionHeader
          title="Connect from your computer"
          description="Pick your assistant and follow the steps. You sign in once with your platform account."
        />
        <CardContent className="px-6 pb-6 space-y-4 text-sm">
          <div role="tablist" className="flex flex-wrap gap-2">
            {data.clients.map((c) => (
              <Button
                key={c.key}
                role="tab"
                aria-selected={c.key === activeClient?.key}
                variant={c.key === activeClient?.key ? "default" : "outline"}
                size="sm"
                onClick={() => setClient(c.key)}
              >
                {c.label}
              </Button>
            ))}
          </div>
          {activeClient && (
            <ol className="space-y-3">
              {activeClient.steps.map((step, i) => (
                <li key={i} className="space-y-1.5">
                  <div>
                    <span className="text-muted-foreground">{i + 1}.</span>{" "}
                    {step.title}
                  </div>
                  {step.code && <CopyBlock code={step.code} />}
                </li>
              ))}
            </ol>
          )}
        </CardContent>
      </Card>

      <Card>
        <SectionHeader
          title="Git provider"
          description="Pull requests and repositories are a second connection with the provider’s own sign-in. It is separate from your platform account."
        />
        <CardContent className="px-6 pb-6 space-y-2 text-sm">
          <ul className="divide-y divide-border rounded-md border border-border">
            {data.git.providers.map((p) => (
              <li
                key={p.key}
                className={
                  "space-y-2 px-4 py-3" + (p.used ? "" : " opacity-60")
                }
              >
                <div className="flex items-center justify-between gap-3">
                  <span className="font-medium">{p.label}</span>
                  {p.used ? <StatusDot tone="success">Used by this platform</StatusDot> : null}
                </div>
                {p.note && (
                  <div className="text-xs text-muted-foreground">{p.note}</div>
                )}
                {p.command && <CopyBlock code={p.command} />}
              </li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </>
  );
}
