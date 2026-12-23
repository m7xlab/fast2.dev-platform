import { ExternalLink, Loader2 } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/Card";
import { type PlatformVersion, usePlatformVersion } from "@/lib/platformVersion";

const UPGRADE_COMMANDS = "pip install -U fast2dev\nf2dev upgrade";

function formatDate(value: string | null) {
  return value ? new Date(value).toLocaleDateString(undefined, { dateStyle: "medium" }) : "—";
}

function Status({ data }: { data: PlatformVersion }) {
  switch (data.level) {
    case "current":
      return <Badge tone="success">Up to date</Badge>;
    case "update":
      return <Badge tone="info">Update available</Badge>;
    case "outdated":
      return <Badge tone="warning">Upgrade recommended</Badge>;
    case "security":
      return <Badge tone="destructive">Security update available</Badge>;
    default:
      return <Badge>Unknown</Badge>;
  }
}

function summary(data: PlatformVersion) {
  if (!data.check_enabled) return "The release check is switched off for this installation.";
  if (data.error) return "The release server could not be reached. The check runs again later.";
  if (!data.installed) return "The installed version is not recorded yet. It is recorded on the next upgrade.";
  switch (data.level) {
    case "current":
      return "This installation runs the latest release.";
    case "security":
      return `This installation is ${data.behind} release${data.behind === 1 ? "" : "s"} behind, including security fixes. Upgrade as soon as possible.`;
    case "outdated":
      return `This installation is ${data.behind} release${data.behind === 1 ? "" : "s"} behind. Upgrade to keep all components supported and patched.`;
    case "update":
      return "A newer release is available.";
    default:
      return "No platform release could be compared with this installation.";
  }
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-border py-2.5 text-sm last:border-0">
      <span className="text-muted-foreground">{label}</span>
      <span className="font-medium">{children}</span>
    </div>
  );
}

export function AdminPlatformVersion() {
  const { data, isError } = usePlatformVersion(true);

  if (isError) {
    return (
      <p className="p-10 text-center text-sm text-muted-foreground">
        The platform version could not be loaded. Reload the page to try again.
      </p>
    );
  }

  if (!data) {
    return (
      <div className="flex justify-center p-10 text-muted-foreground">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    );
  }

  const needsUpgrade = data.level === "update" || data.level === "outdated" || data.level === "security";

  return (
    <div className="mx-auto max-w-2xl space-y-4">
      <Card>
        <CardHeader className="flex flex-row items-start justify-between gap-4">
          <div className="space-y-1">
            <CardTitle>Platform version</CardTitle>
            <CardDescription>{summary(data)}</CardDescription>
          </div>
          <Status data={data} />
        </CardHeader>
        <CardContent>
          <Row label="Installed">{data.installed ? `v${data.installed}` : "—"}</Row>
          <Row label="Latest release">
            {data.latest ? (
              <a
                href={data.latest_url ?? data.releases_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 hover:underline"
              >
                v{data.latest} <ExternalLink className="h-3 w-3" />
              </a>
            ) : (
              "—"
            )}
          </Row>
          <Row label="Released">{formatDate(data.latest_published_at)}</Row>
          <Row label="Releases behind">{data.behind}</Row>
          <Row label="Last checked">{formatDate(data.checked_at)}</Row>
        </CardContent>
      </Card>

      {needsUpgrade && (
        <Card>
          <CardHeader>
            <CardTitle>How to upgrade</CardTitle>
            <CardDescription>
              Run on the machine that holds this installation's deployment files.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <pre className="overflow-x-auto rounded-md border border-border bg-muted/40 p-3 font-mono text-xs">
              {UPGRADE_COMMANDS}
            </pre>
            <a
              href={data.releases_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground hover:underline"
            >
              Release notes <ExternalLink className="h-3 w-3" />
            </a>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
