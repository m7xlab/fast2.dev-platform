import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/stores/auth";
import { tokens, api } from "@/lib/api";
import { signOut } from "@/lib/signOut";
import { useUi } from "@/stores/ui";
import { Card, CardContent } from "@/components/Card";
import { Button } from "@/components/Button";
import { SectionHeader } from "@/components/SectionHeader";
import { ThemeCardGrid } from "@/components/ThemeCardGrid";
import { ThemeSwitcher } from "@/components/ThemeSwitcher";
import { McpHubTab } from "@/routes/profile/McpHubTab";
import { Camera, Link as LinkIcon, Loader2, Trash2 } from "lucide-react";

/**
 * Profile page.
 *
 * Two tabs:
 *  - Identity      → username, email, Keycloak sub, groups, roles, sign out
 *  - Preferences   → theme picker + avatar URL field (PATCH /api/profile)
 *
 * Deep-link support: /profile#preferences jumps straight to the Preferences
 * tab (the avatar menu's "Preferences" link uses this hash).
 */

export function Profile() {
  const { user, setUser } = useAuth();
  const { tone, setTone, themePreference, setThemePreference } = useUi();
  const [tab, setTab] = useState<"identity" | "preferences" | "mcp">(
    "identity",
  );

  // /profile#preferences deep-link
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (window.location.hash === "#preferences") {
      setTab("preferences");
      window.scrollTo({ top: 0, behavior: "smooth" });
    } else if (window.location.hash === "#mcp") {
      setTab("mcp");
    }
  }, []);

  async function handleLogout() {
    setUser(null);
    await signOut();
  }

  if (!user) {
    return <p className="text-sm text-muted-foreground">Not signed in.</p>;
  }
  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <header>
        <h1 className="text-xl font-semibold tracking-tight">Profile</h1>
        <p className="text-sm text-muted-foreground">
          Manage your identity and personal preferences.
        </p>
      </header>

      {/* Tab nav */}
      <div role="tablist" className="flex border-b border-border">
        <button
          role="tab"
          aria-selected={tab === "identity"}
          onClick={() => setTab("identity")}
          className={
            "px-4 py-2 text-sm font-medium transition-colors " +
            (tab === "identity"
              ? "border-b-2 border-primary text-foreground"
              : "text-muted-foreground hover:text-foreground")
          }
        >
          Identity
        </button>
        <button
          role="tab"
          aria-selected={tab === "preferences"}
          onClick={() => setTab("preferences")}
          className={
            "px-4 py-2 text-sm font-medium transition-colors " +
            (tab === "preferences"
              ? "border-b-2 border-primary text-foreground"
              : "text-muted-foreground hover:text-foreground")
          }
        >
          Preferences
        </button>
        <button
          role="tab"
          aria-selected={tab === "mcp"}
          onClick={() => setTab("mcp")}
          className={
            "px-4 py-2 text-sm font-medium transition-colors " +
            (tab === "mcp"
              ? "border-b-2 border-primary text-foreground"
              : "text-muted-foreground hover:text-foreground")
          }
        >
          MCP Hub
        </button>
      </div>

      {tab === "identity" && (
        <>
          <Card>
            <SectionHeader title="Identity" />
            <CardContent className="px-6 pb-6 space-y-2 text-sm">
              <div>
                <span className="text-muted-foreground">Username:</span>{" "}
                {user.username}
              </div>
              {user.email && (
                <div>
                  <span className="text-muted-foreground">Email:</span>{" "}
                  {user.email}
                </div>
              )}
              <div>
                <span className="text-muted-foreground">Keycloak sub:</span>{" "}
                <code>{user.sub}</code>
              </div>
              <div>
                <span className="text-muted-foreground">Groups:</span>{" "}
                {(user.groups ?? []).join(", ") || "—"}
              </div>
              <div>
                <span className="text-muted-foreground">Roles:</span>{" "}
                {(user.roles ?? []).join(", ") || "—"}
              </div>
            </CardContent>
          </Card>
          <Button variant="destructive" onClick={handleLogout}>
            Sign out
          </Button>
        </>
      )}

      {tab === "mcp" && <McpHubTab />}

      {tab === "preferences" && (
        <>
          <Card>
            <SectionHeader
              title="Theme mode"
              description={
                <>
                  Light or Dark appearance. Pick <em>System</em> to follow the
                  OS preference.
                </>
              }
            />
            <CardContent className="px-6 pb-6">
              <ThemeSwitcher
                value={themePreference}
                onChange={(p) => {
                  setThemePreference(p);
                  api
                    .patch("/api/profile", { theme_preference: p })
                    .catch(() => {
                      /* tolerate; localStorage still wins */
                    });
                }}
              />
            </CardContent>
          </Card>
          <Card>
            <SectionHeader
              title="Color tone"
              description={
                <>
                  Independent of light/dark — pick the brand palette you prefer.
                </>
              }
            />
            <CardContent className="px-6 pb-6">
              <ThemeCardGrid
                active={tone}
                onSelect={(t) => {
                  setTone(t);
                  api.patch("/api/profile", { tone: t }).catch(() => {
                    /* tolerate; localStorage still wins */
                  });
                }}
              />
            </CardContent>
          </Card>
          <Card>
            <SectionHeader title="Avatar" />
            <CardContent className="px-6 pb-6">
              <AvatarEditor />
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}

function AvatarEditor() {
  const { user, setUser } = useAuth();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // The avatar URL the SPA actually renders. Mirrors ``user.avatar_url``
  // until the user picks a new file (then it previews the local data
  // URL until the upload completes).
  const [renderedUrl, setRenderedUrl] = useState<string | undefined>(
    user?.avatar_url,
  );
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [savedAt, setSavedAt] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);

  // Reset if the auth user changes (login / logout / refresh).
  useEffect(() => {
    setRenderedUrl(user?.avatar_url);
    setPreviewUrl(null);
    setPendingFile(null);
    setError(null);
    setSavedAt(null);
  }, [user?.avatar_url]);

  const isCustomAvatar =
    // Trust the auth user payload's ``has_avatar_data``
    // (set by /api/auth/me after a custom upload) as the authoritative
    // signal. Fall back to the URL-prefix heuristic for legacy Keycloak
    // gravatar URLs that pointed at RustFS ``/avatars/...`` paths.
    Boolean(user?.has_avatar_data) ||
    (typeof renderedUrl === "string" &&
      (renderedUrl.startsWith("/api/profile/avatar/") ||
        renderedUrl.includes("/avatars/")));

  // URL mode (Gravatar, external image, etc).
  const [urlInput, setUrlInput] = useState<string>("");
  const [urlSubmitting, setUrlSubmitting] = useState(false);

  // Pre-fill the URL box with whatever is currently on the avatar field
  // so the user can tweak an external URL they already have (Keycloak
  // gravatar, S3 public URL, …) without copy-pasting from a tooltip.
  useEffect(() => {
    if (
      !urlInput &&
      renderedUrl &&
      !renderedUrl.startsWith("/api/profile/avatar/")
    ) {
      setUrlInput(renderedUrl);
    }
    // We only want to pre-fill once on mount or when the user switches
    // from upload to URL mode. Skipping `urlInput` from deps keeps the
    // input editable without re-filling it on every keystroke.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [renderedUrl]);

  async function saveFromUrl() {
    const trimmed = urlInput.trim();
    if (!trimmed) return;
    if (!/^https:\/\//i.test(trimmed)) {
      setError("URL must start with https://");
      return;
    }
    setUrlSubmitting(true);
    setError(null);
    try {
      const access = tokens.access;
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
        Accept: "application/json",
      };
      if (access) headers["Authorization"] = `Bearer ${access}`;
      const res = await fetch("/api/profile/avatar/url", {
        method: "POST",
        credentials: "include",
        headers,
        body: JSON.stringify({ url: trimmed }),
      });
      const text = await res.text();
      const parsed = text ? safeJson(text) : undefined;
      if (!res.ok) {
        const detail =
          parsed && typeof parsed === "object" && "detail" in parsed
            ? String((parsed as { detail: unknown }).detail)
            : res.statusText;
        throw new Error(detail);
      }
      const body = parsed as { avatar_url?: string };
      const newUrl = body.avatar_url ?? trimmed;
      // Flip has_avatar_data so isCustomAvatar stays true
      // without re-fetching /api/auth/me.
      setUser({
        ...(user as NonNullable<typeof user>),
        avatar_url: newUrl,
        has_avatar_data: true,
      });
      setRenderedUrl(newUrl);
      setSavedAt(Date.now());
      window.setTimeout(() => setSavedAt(null), 1800);
    } catch (e) {
      setError((e as Error).message ?? "URL save failed");
    } finally {
      setUrlSubmitting(false);
    }
  }

  function onPickFile(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f) return;
    setError(null);
    // Local-only validation — the backend re-validates too, but
    // catching it client-side gives a snappier error.
    if (!/^image\/(png|jpeg|jpg|webp)$/i.test(f.type)) {
      setError("Please pick a PNG, JPEG, or WebP image.");
      return;
    }
    if (f.size > 5 * 1024 * 1024) {
      setError("Image must be 5 MB or smaller.");
      return;
    }
    setPendingFile(f);
    const url = URL.createObjectURL(f);
    setPreviewUrl(url);
  }

  function clearPick() {
    setPendingFile(null);
    setPreviewUrl(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }

  async function save() {
    if (!pendingFile) return;
    setSubmitting(true);
    setError(null);
    try {
      const fd = new FormData();
      fd.append("file", pendingFile);
      const access = tokens.access;
      const headers: Record<string, string> = { Accept: "application/json" };
      if (access) headers["Authorization"] = `Bearer ${access}`;
      // We deliberately use raw fetch() here because ``api.post``
      // JSON-serialises the body. The backend expects multipart.
      const res = await fetch("/api/profile/avatar", {
        method: "POST",
        body: fd,
        headers,
        credentials: "include",
      });
      const text = await res.text();
      const parsed = text ? safeJson(text) : undefined;
      if (!res.ok) {
        const detail =
          parsed && typeof parsed === "object" && "detail" in parsed
            ? String((parsed as { detail: unknown }).detail)
            : res.statusText;
        throw new Error(detail);
      }
      const body = parsed as { avatar_url?: string; user_id?: number };
      const newUrl = body.avatar_url ?? renderedUrl;
      // Update the auth store so the topbar avatar updates immediately.
      // Flip has_avatar_data so isCustomAvatar stays true
      // without re-fetching /api/auth/me.
      setUser({
        ...(user as NonNullable<typeof user>),
        avatar_url: newUrl,
        has_avatar_data: true,
      });
      setRenderedUrl(newUrl);
      clearPick();
      setSavedAt(Date.now());
      window.setTimeout(() => setSavedAt(null), 1800);
    } catch (e) {
      setError((e as Error).message ?? "Upload failed");
    } finally {
      setSubmitting(false);
    }
  }

  async function removePhoto() {
    if (!user) return;
    setRemoving(true);
    setError(null);
    try {
      // The dev-bypass synthetic user has id=-1; the SPA never sees
      // that id (AuthBootstrap removes it before render), so the
      // common path is ``user.sub`` lookup. We fall back to the
      // /api/auth/me user payload's id, which is the real DB PK.
      const me = await api.get<{
        principal: { sub: string };
        user: { id: number };
      }>("/api/auth/me");
      const targetId = me?.user?.id ?? -1;
      await api.del(`/api/profile/avatar/${targetId}`);
      // Restore the Keycloak gravatar URL (or undefined if no avatar
      // was set there).
      const fallback = user.avatar_url?.startsWith("/api/profile/avatar/")
        ? undefined
        : user.avatar_url;
      // Clear has_avatar_data so the SPA's
      // isCustomAvatar detection reverts to false.
      setUser({ ...user, avatar_url: fallback, has_avatar_data: false });
      setRenderedUrl(fallback);
    } catch (e) {
      setError((e as Error).message ?? "Remove failed");
    } finally {
      setRemoving(false);
    }
  }

  const displayUrl = previewUrl ?? renderedUrl;

  return (
    <div className="space-y-4 p-6">
      <div className="flex items-center gap-4">
        {displayUrl ? (
          <img
            src={displayUrl}
            alt=""
            className="h-16 w-16 rounded-full border border-border object-cover"
            key={displayUrl /* force reload when URL changes */}
          />
        ) : (
          <div className="flex h-16 w-16 items-center justify-center rounded-full bg-muted text-xs text-muted-foreground">
            none
          </div>
        )}
        <div className="flex-1">
          <input
            ref={fileInputRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            onChange={onPickFile}
            className="hidden"
            data-testid="avatar-file-input"
          />
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => fileInputRef.current?.click()}
            disabled={submitting}
            data-testid="avatar-upload-button"
          >
            <Camera className="h-3.5 w-3.5" />
            {pendingFile ? "Choose another" : "Upload photo"}
          </Button>
          {isCustomAvatar && (
            <button
              type="button"
              onClick={removePhoto}
              disabled={removing || submitting}
              className="ml-3 text-xs text-muted-foreground underline-offset-2 hover:text-destructive hover:underline disabled:opacity-50"
              data-testid="avatar-remove-link"
            >
              {removing ? (
                <Loader2 className="inline h-3 w-3 animate-spin" />
              ) : (
                <Trash2 className="mr-0.5 inline h-3 w-3" />
              )}
              Remove photo
            </button>
          )}
        </div>
      </div>

      {/* URL / Gravatar mode. Lets the user paste any public
          HTTPS image URL (Gravatar, a CDN, the previous Keycloak URL)
          and store it as the avatar. Server fetches, re-encodes, and
          uploads to RustFS exactly like the multipart path. */}
      <div className="rounded-md border border-border bg-muted/30 p-3">
        <label
          htmlFor="avatar-url-input"
          className="mb-2 flex items-center gap-2 text-xs font-medium text-muted-foreground"
        >
          <LinkIcon className="h-3.5 w-3.5" />
          Or use an image URL (Gravatar, CDN, …)
        </label>
        <div className="flex gap-2">
          <input
            id="avatar-url-input"
            type="url"
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
            placeholder="https://www.gravatar.com/avatar/…"
            disabled={urlSubmitting}
            className="flex-1 rounded-md border border-border bg-background px-3 py-2 text-sm placeholder:text-muted-foreground/60 focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary disabled:opacity-50"
            data-testid="avatar-url-input"
          />
          <Button
            type="button"
            onClick={saveFromUrl}
            disabled={urlSubmitting || !urlInput.trim()}
            size="sm"
            data-testid="avatar-url-save"
          >
            {urlSubmitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              "Save URL"
            )}
          </Button>
        </div>
      </div>

      {pendingFile && (
        <div className="flex items-center gap-2 rounded-md border border-border bg-muted/40 p-2 text-sm">
          <span className="flex-1 truncate text-xs text-muted-foreground">
            Selected: <code>{pendingFile.name}</code> (
            {Math.round(pendingFile.size / 1024)} KB)
          </span>
          <Button onClick={save} size="sm" disabled={submitting}>
            {submitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              "Save"
            )}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={clearPick}
            disabled={submitting}
          >
            Cancel
          </Button>
        </div>
      )}

      {savedAt && (
        <span className="text-xs text-emerald-600 dark:text-emerald-400">
          Avatar updated.
        </span>
      )}
      {error && <span className="text-xs text-destructive">{error}</span>}

      <p className="text-xs text-muted-foreground">
        PNG, JPEG or WebP up to 5 MB. We'll resize and center-crop to a 256×256
        PNG before saving. Keycloak-managed profile picture is restored when you
        click <em>Remove photo</em>.
      </p>
    </div>
  );
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}
