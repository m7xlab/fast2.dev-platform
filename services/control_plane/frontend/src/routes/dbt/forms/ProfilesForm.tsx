/**
 * ProfilesForm — masked editor for ``profiles.yml``.
 *
 * Per-target NON-SECRET fields are normal inputs; credential keys
 * (keyfile, keyfile_json, password, token, private_key_path,
 * oauth_client_secret, …) are tri-state: **keep / replace / clear**.
 * Existing values are NEVER displayed; replacements are write-only and
 * are masked out of diffs / audit artefacts server-side.
 */
import { useMemo, useState } from "react";
import { KeyRound, Lock, Save, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import type { ConfigFileView, Patch, SecretOp, StageBody } from "../api";
import { FormSection, Segmented, TextInput } from "./fields";

interface Props {
  view: ConfigFileView;
  canEdit: boolean;
  onSave: (body: StageBody) => void | Promise<void>;
  saving?: boolean;
}

/** Credential key names the tri-state controls manage. */
const SECRET_KEYS = [
  "keyfile",
  "keyfile_json",
  "password",
  "token",
  "private_key_path",
  "private_key_passphrase",
  "oauth_client_secret",
  "oauth_client_id",
];

type SecretAction = "keep" | "replace" | "clear";

function str(v: unknown): string {
  return v === null || v === undefined ? "" : String(v);
}

export function ProfilesForm({ view, canEdit, onSave, saving }: Props) {
  const doc = (view.parsed ?? {}) as Record<string, unknown>;
  const rootKey = useMemo(() => Object.keys(doc)[0] ?? "", [doc]);
  const profile = (doc[rootKey] ?? {}) as Record<string, unknown>;
  const outputs = (profile.outputs ?? {}) as Record<string, unknown>;
  const targetNames = Object.keys(outputs);

  const [target, setTarget] = useState(() => str(profile.target) || targetNames[0] || "");
  const targetDoc = (outputs[target] ?? {}) as Record<string, unknown>;

  // Non-secret fields as strings (original values keep their type).
  const [fields, setFields] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      Object.entries(targetDoc).filter(([k]) => !SECRET_KEYS.includes(k)).map(([k, v]) => [k, str(v)]),
    ),
  );
  const [secrets, setSecrets] = useState<
    Record<string, { action: SecretAction; value: string }>
  >({});

  // Reset the local state when the target tab changes.
  const switchTarget = (t: string) => {
    setTarget(t);
    const tDoc = (outputs[t] ?? {}) as Record<string, unknown>;
    setFields(
      Object.fromEntries(
        Object.entries(tDoc).filter(([k]) => !SECRET_KEYS.includes(k)).map(([k, v]) => [k, str(v)]),
      ),
    );
    setSecrets({});
  };

  const maskedPaths = useMemo(
    () => new Set(view.secrets.map((s) => s.path.join("."))),
    [view.secrets],
  );
  const isSet = (key: string) => maskedPaths.has([rootKey, "outputs", target, key].join("."));

  const dirtyPatches = (): Patch[] => {
    const patches: Patch[] = [];
    for (const [k, v] of Object.entries(fields)) {
      if (v !== str(targetDoc[k])) patches.push({ path: [rootKey, "outputs", target, k], value: v });
    }
    for (const k of Object.keys(targetDoc)) {
      if (!SECRET_KEYS.includes(k) && !(k in fields)) {
        patches.push({ path: [rootKey, "outputs", target, k], value: null });
      }
    }
    return patches;
  };

  const secretOps = (): SecretOp[] =>
    Object.entries(secrets)
      .filter(([, s]) => s.action !== "keep")
      .map(([key, s]) => ({
        path: [rootKey, "outputs", target, key],
        action: s.action,
        ...(s.action === "replace" ? { value: s.value } : {}),
      }));

  const patches = dirtyPatches();
  const ops = secretOps();
  const missingValues = ops.some((o) => o.action === "replace" && !String(o.value ?? "").trim());

  const save = () =>
    void onSave({
      ...(patches.length ? { patches } : {}),
      ...(ops.length ? { secrets: ops } : {}),
    });

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
        <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <span>
          Credential values are never displayed. <strong>Replace</strong> sends a write-only value
          (masked in diffs and audit logs); <strong>Clear</strong> removes the credential.
        </span>
      </div>

      <FormSection
        icon={KeyRound}
        title={`Profile “${rootKey}”`}
        help="Connection targets — non-secret fields are editable below"
        right={
          <Segmented
            options={targetNames.map((t) => ({ value: t, label: t }))}
            value={target}
            onChange={switchTarget}
            disabled={!canEdit || targetNames.length === 0}
          />
        }
      >
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {Object.entries(fields).map(([k, v]) => (
            <TextInput
              key={k}
              label={k}
              value={v}
              onChange={(nv) => setFields((s) => ({ ...s, [k]: nv }))}
              disabled={!canEdit}
              mono
            />
          ))}
        </div>
      </FormSection>

      <FormSection
        icon={ShieldCheck}
        title="Credentials"
        help="Tri-state per field — keep (unchanged) / replace (write-only) / clear (remove)"
      >
        <div className="flex flex-col gap-2">
          {SECRET_KEYS.map((key) => {
            const set = isSet(key);
            const state = secrets[key] ?? { action: "keep" as SecretAction, value: "" };
            return (
              <div
                key={key}
                className="flex flex-wrap items-center gap-3 rounded-md border border-border/60 bg-muted/10 px-3 py-2"
              >
                <KeyRound className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                <span className="w-52 font-mono text-xs text-foreground">{key}</span>
                <Badge tone={set ? "warning" : "neutral"}>{set ? "set (masked)" : "not set"}</Badge>
                <Segmented
                  options={[
                    { value: "keep", label: "Keep" },
                    { value: "replace", label: "Replace" },
                    { value: "clear", label: "Clear" },
                  ]}
                  value={state.action}
                  disabled={!canEdit}
                  onChange={(a) =>
                    setSecrets((s) => ({ ...s, [key]: { action: a as SecretAction, value: s[key]?.value ?? "" } }))
                  }
                />
                {state.action === "replace" && (
                  <input
                    type="password"
                    value={state.value}
                    placeholder="write-only replacement value"
                    autoComplete="new-password"
                    onChange={(e) =>
                      setSecrets((s) => ({ ...s, [key]: { ...s[key], action: "replace", value: e.target.value } }))
                    }
                    className="flex-1 rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  />
                )}
                {state.action === "clear" && !set && (
                  <span className="text-xs text-muted-foreground">nothing to clear — field stays absent</span>
                )}
              </div>
            );
          })}
        </div>
      </FormSection>

      {canEdit && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-xs text-muted-foreground">
            {patches.length + ops.length
              ? `${patches.length} field change(s) · ${ops.length} credential action(s)`
              : "No unsaved changes"}
          </span>
          <Button onClick={save} disabled={(!patches.length && !ops.length) || missingValues || saving}>
            <Save className="mr-1.5 h-3.5 w-3.5" />
            {saving ? "Staging…" : "Stage changes"}
          </Button>
        </div>
      )}
    </div>
  );
}
