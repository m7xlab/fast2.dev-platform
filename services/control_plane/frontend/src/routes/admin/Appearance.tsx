import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  Copy,
  Loader2,
  RotateCcw,
  Trash2,
  Upload,
} from "lucide-react";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/Card";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import {
  BRANDING_QUERY_KEY,
  LOGO_ACCEPT,
  deleteLogo,
  resetBranding,
  uploadLogo,
  useBranding,
  validateLogoFile,
  type BrandingState,
  type LogoSlot,
} from "@/lib/branding";

/**
 * /admin/appearance — custom company logos.
 *
 * Two slots backed by ``/api/branding`` (``app/routers/branding.py``):
 *   - vertical   → login page
 *   - horizontal → app sidebar header
 * If only one is uploaded it is used in both places; with none, the
 * bundled fast2.dev logos (light / dark variants) are shown. Writes are
 * admin-only server-side; every write returns the fresh branding state
 * which is pushed into the query cache so the header and login page
 * switch immediately.
 */

const SLOT_COPY: Record<
  LogoSlot,
  { title: string; desc: string; defaults: { light: string; dark: string } }
> = {
  vertical: {
    title: "Vertical logo",
    desc: "Shown on the login page. Also used in the header when no horizontal logo is uploaded.",
    defaults: {
      light: "/logo-vertical-light.png",
      dark: "/logo-vertical-dark.png",
    },
  },
  horizontal: {
    title: "Horizontal logo",
    desc: "Shown in the app header. Also used on the login page when no vertical logo is uploaded.",
    defaults: {
      light: "/logo-horizontal-light-bg.png",
      dark: "/logo-horizontal-dark-bg.png",
    },
  },
};

const DEFAULT_KEYCLOAK_SNIPPET =
  '<img src="https://fast2.dev/logo-vertical-light.png" alt="Fast2.Dev Logo" style="width: 200px; height: 200px;">';

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export function AdminAppearance() {
  const queryClient = useQueryClient();
  const branding = useBranding();
  const [resetting, setResetting] = useState(false);
  const state = branding.data;

  function applyState(next: BrandingState) {
    queryClient.setQueryData(BRANDING_QUERY_KEY, next);
  }

  async function resetAll() {
    if (!confirm("Remove all custom logos and restore the fast2.dev default?")) {
      return;
    }
    setResetting(true);
    try {
      applyState(await resetBranding());
      toast.success("Logos reset to fast2.dev default");
    } catch (e) {
      toast.error(`Reset failed: ${(e as Error).message}`);
    } finally {
      setResetting(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">Appearance</h2>
          <p className="text-sm text-muted-foreground">
            Replace the fast2.dev logo with your company logo. PNG, JPEG,
            WebP or SVG, up to 5 MB. One image per slot is used for both
            light and dark themes.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={resetAll}
          disabled={!state?.custom || resetting}
        >
          {resetting ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <RotateCcw className="h-3.5 w-3.5" />
          )}
          Reset to fast2.dev default
        </Button>
      </header>

      <KeycloakCaution hasCustom={Boolean(state?.effective.vertical)} />

      {branding.isLoading && (
        <div className="flex justify-center p-8 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      )}

      {branding.error && (
        <Card>
          <CardContent className="space-y-2 p-6 text-sm">
            <p className="font-medium text-destructive">Load failed</p>
            <pre className="overflow-auto rounded bg-muted p-3 text-xs">
              {String((branding.error as Error).message ?? branding.error)}
            </pre>
          </CardContent>
        </Card>
      )}

      {state && (
        <div className="grid gap-4 md:grid-cols-2">
          <LogoSlotCard slot="vertical" state={state} onChange={applyState} />
          <LogoSlotCard slot="horizontal" state={state} onChange={applyState} />
        </div>
      )}
    </div>
  );
}

function KeycloakCaution({ hasCustom }: { hasCustom: boolean }) {
  const [copied, setCopied] = useState(false);
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const snippet = hasCustom
    ? `<img src="${origin}/api/branding/logo/vertical" alt="Company Logo" style="width: 200px; height: 200px;">`
    : DEFAULT_KEYCLOAK_SNIPPET;

  async function copy() {
    try {
      await navigator.clipboard.writeText(snippet);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast.error("Copy failed — select the snippet and copy it manually.");
    }
  }

  return (
    <div
      role="alert"
      className="flex gap-3 rounded-md border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
    >
      <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" />
      <div className="min-w-0 flex-1 space-y-2">
        <p className="font-semibold">Caution — the Keycloak login screen is separate</p>
        <p>
          Users sign in on the Keycloak page, which does not use these
          logos. Update it too in Keycloak:{" "}
          <strong>Realm Settings → HTML Display name</strong>, and paste
          this snippet:
        </p>
        <div className="flex items-start gap-2">
          <pre className="min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap break-all rounded border border-amber-300 bg-white/70 p-2 font-mono text-xs text-foreground dark:border-amber-800 dark:bg-black/30">
            {snippet}
          </pre>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={copy}
            aria-label="Copy snippet"
            className="shrink-0 bg-white/70 dark:bg-black/30"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copied" : "Copy"}
          </Button>
        </div>
        {!hasCustom && (
          <p className="text-xs opacity-80">
            No custom logo yet — this is the default fast2.dev example.
            Upload a logo to get a snippet pointing at your own image.
          </p>
        )}
      </div>
    </div>
  );
}

function LogoSlotCard({
  slot,
  state,
  onChange,
}: {
  slot: LogoSlot;
  state: BrandingState;
  onChange: (next: BrandingState) => void;
}) {
  const copy = SLOT_COPY[slot];
  const other: LogoSlot = slot === "vertical" ? "horizontal" : "vertical";
  const own = state.logos[slot];
  const effectiveUrl = state.effective[slot];
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"upload" | "remove" | null>(null);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  function onPickFile(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f) return;
    setError(null);
    // Local-only validation — the backend re-validates too.
    const problem = validateLogoFile(f);
    if (problem) {
      setError(problem);
      if (fileInputRef.current) fileInputRef.current.value = "";
      return;
    }
    setPendingFile(f);
    setPreviewUrl(URL.createObjectURL(f));
  }

  function clearPick() {
    setPendingFile(null);
    setPreviewUrl(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }

  async function save() {
    if (!pendingFile) return;
    setBusy("upload");
    setError(null);
    try {
      onChange(await uploadLogo(slot, pendingFile));
      clearPick();
      toast.success(`${copy.title} saved`);
    } catch (e) {
      setError((e as Error).message ?? "Upload failed");
    } finally {
      setBusy(null);
    }
  }

  async function remove() {
    setBusy("remove");
    setError(null);
    try {
      onChange(await deleteLogo(slot));
      toast.success(`${copy.title} removed`);
    } catch (e) {
      setError((e as Error).message ?? "Remove failed");
    } finally {
      setBusy(null);
    }
  }

  const shown = previewUrl ?? effectiveUrl;
  let status: string;
  if (previewUrl) status = "Preview — not saved yet";
  else if (own)
    status = `Custom logo · ${own.mime.replace("image/", "").replace("+xml", "").toUpperCase()} · ${formatBytes(own.size_bytes)}${
      own.updated_at ? ` · ${new Date(own.updated_at).toLocaleString()}` : ""
    }`;
  else if (effectiveUrl) status = `Using the ${other} logo (fallback)`;
  else status = "fast2.dev default";

  return (
    <Card>
      <CardHeader>
        <CardTitle>{copy.title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">{copy.desc}</p>
        <div className="grid grid-cols-2 overflow-hidden rounded-md border border-border">
          {(["light", "dark"] as const).map((tone) => (
            <div
              key={tone}
              className={
                tone === "light"
                  ? "flex h-32 items-center justify-center bg-white p-3"
                  : "flex h-32 items-center justify-center bg-[#0A0A0E] p-3"
              }
              title={`${tone} theme`}
            >
              <img
                src={shown ?? copy.defaults[tone]}
                alt=""
                key={shown ?? copy.defaults[tone]}
                className="max-h-full max-w-full object-contain"
              />
            </div>
          ))}
        </div>
        <p className="text-xs text-muted-foreground" data-testid={`branding-${slot}-status`}>
          {status}
        </p>

        <input
          ref={fileInputRef}
          type="file"
          accept={LOGO_ACCEPT}
          onChange={onPickFile}
          className="hidden"
          data-testid={`branding-${slot}-file-input`}
        />
        <div className="flex flex-wrap gap-2">
          {pendingFile ? (
            <>
              <Button size="sm" onClick={save} disabled={busy !== null}>
                {busy === "upload" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Check className="h-3.5 w-3.5" />
                )}
                Save
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={clearPick}
                disabled={busy !== null}
              >
                Cancel
              </Button>
            </>
          ) : (
            <Button
              size="sm"
              variant="outline"
              onClick={() => fileInputRef.current?.click()}
              disabled={busy !== null}
              data-testid={`branding-${slot}-upload-button`}
            >
              <Upload className="h-3.5 w-3.5" />
              {own ? "Replace logo" : "Upload logo"}
            </Button>
          )}
          {own && !pendingFile && (
            <Button
              size="sm"
              variant="outline"
              onClick={remove}
              disabled={busy !== null}
            >
              {busy === "remove" ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Trash2 className="h-3.5 w-3.5" />
              )}
              Remove
            </Button>
          )}
        </div>
        {error && <p className="text-xs text-destructive">{error}</p>}
      </CardContent>
    </Card>
  );
}
