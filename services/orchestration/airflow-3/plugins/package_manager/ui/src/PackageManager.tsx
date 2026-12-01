import { CSSProperties, useCallback, useEffect, useState } from "react";
import { api, PackageList, RolloutState } from "./api";

type Pending = { operation: "add" | "remove" | "update" | "rollback"; package: string } | null;

const COLOR_BG = "var(--chakra-colors-chakra-body-bg, #ffffff)";
const COLOR_BORDER = "var(--chakra-colors-chakra-border-color, #e2e8f0)";
const COLOR_TEXT = "var(--chakra-colors-chakra-body-text, #1a202c)";
const COLOR_MUTED = "var(--chakra-colors-chakra-subtext-text, #4a5568)";
const COLOR_PRIMARY = "var(--chakra-colors-blue-500, #3182ce)";
const COLOR_DANGER = "var(--chakra-colors-red-500, #e53e3e)";
const COLOR_WARNING = "var(--chakra-colors-yellow-500, #d69e2e)";
const COLOR_GRAY_100 = "var(--chakra-colors-gray-100, #edf2f7)";

const styles: Record<string, CSSProperties> = {
  page: { maxWidth: 1100, margin: "0 auto", padding: 24, color: COLOR_TEXT, fontFamily: "system-ui, -apple-system, sans-serif" },
  h1: { fontSize: 24, fontWeight: 600, margin: "0 0 24px" },
  h2: { fontSize: 16, fontWeight: 600, margin: "0 0 16px" },
  card: { background: COLOR_BG, border: `1px solid ${COLOR_BORDER}`, borderRadius: 6, padding: 20, marginBottom: 20 },
  error: { background: "#fff5f5", border: `1px solid ${COLOR_DANGER}`, color: COLOR_DANGER, padding: 12, borderRadius: 6, marginBottom: 20 },
  row: { display: "flex", alignItems: "center", gap: 12 },
  input: { flex: 1, padding: "8px 12px", border: `1px solid ${COLOR_BORDER}`, borderRadius: 4, fontSize: 14, background: COLOR_BG, color: COLOR_TEXT },
  button: { padding: "8px 16px", border: "none", borderRadius: 4, background: COLOR_PRIMARY, color: "white", cursor: "pointer", fontSize: 14, fontWeight: 500 },
  buttonGhost: { padding: "6px 12px", border: `1px solid ${COLOR_BORDER}`, borderRadius: 4, background: "transparent", color: COLOR_TEXT, cursor: "pointer", fontSize: 13 },
  buttonDanger: { padding: "6px 12px", border: "none", borderRadius: 4, background: COLOR_DANGER, color: "white", cursor: "pointer", fontSize: 13 },
  buttonWarning: { padding: "6px 12px", border: "none", borderRadius: 4, background: COLOR_WARNING, color: "white", cursor: "pointer", fontSize: 13 },
  buttonDisabled: { opacity: 0.5, cursor: "not-allowed" },
  table: { width: "100%", borderCollapse: "collapse" },
  th: { textAlign: "left", padding: "10px 12px", background: COLOR_GRAY_100, borderBottom: `1px solid ${COLOR_BORDER}`, fontSize: 13, fontWeight: 600 },
  td: { padding: "10px 12px", borderBottom: `1px solid ${COLOR_BORDER}`, fontSize: 14 },
  tdRight: { padding: "10px 12px", borderBottom: `1px solid ${COLOR_BORDER}`, fontSize: 14, textAlign: "right" },
  muted: { color: COLOR_MUTED, fontSize: 13 },
  code: { fontFamily: "monospace", background: COLOR_GRAY_100, padding: "2px 6px", borderRadius: 3, fontSize: 13 },
  backdrop: { position: "fixed", inset: 0, background: "rgba(0,0,0,0.4)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000 },
  modal: { background: COLOR_BG, borderRadius: 8, padding: 24, minWidth: 380, maxWidth: 560, color: COLOR_TEXT },
};

export function PackageManager() {
  const [data, setData] = useState<PackageList | null>(null);
  const [status, setStatus] = useState<RolloutState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setError(null);
    try {
      const [list, st] = await Promise.all([api.list(), api.status()]);
      setData(list);
      setStatus(st);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    refresh();
    const id = setInterval(() => api.status().then(setStatus).catch(() => undefined), 5000);
    return () => clearInterval(id);
  }, [refresh]);

  const confirm = async (token: string) => {
    if (!pending) return;
    setBusy(true);
    setError(null);
    try {
      if (pending.operation === "add") await api.add(pending.package, token);
      else if (pending.operation === "remove") await api.remove(pending.package, token);
      else if (pending.operation === "update") {
        const [, newPkg] = pending.package.split("|");
        await api.update(pending.package, newPkg, token);
      } else if (pending.operation === "rollback") await api.rollback(token);
      setPending(null);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const trigger = (op: NonNullable<Pending>["operation"], pkg: string) => setPending({ operation: op, package: pkg });

  return (
    <div style={styles.page}>
      <h1 style={styles.h1}>Packages</h1>

      {error && <div style={styles.error}>{error}</div>}

      <div style={styles.card}>
        <h2 style={styles.h2}>Add a package</h2>
        <AddPackageForm busy={busy} onSubmit={(pkg) => trigger("add", pkg)} />
      </div>

      <div style={styles.card}>
        <div style={{ ...styles.row, marginBottom: 16, justifyContent: "space-between" }}>
          <h2 style={{ ...styles.h2, margin: 0 }}>Installed packages</h2>
          <span style={styles.muted}>
            {data ? `${data.packages.length} package${data.packages.length === 1 ? "" : "s"}` : ""}
          </span>
        </div>
        {data && <PackageTable packages={data.packages} busy={busy} onAction={trigger} />}
        <p style={{ ...styles.muted, marginTop: 12, marginBottom: 0 }}>
          Last modified: {data?.last_modified_by || "—"} at {data?.last_modified_at || "—"}
        </p>
      </div>

      {data?.previous_requirements && data.previous_requirements.length > 0 && (
        <div style={styles.card}>
          <h2 style={styles.h2}>Rollback</h2>
          <p style={{ ...styles.muted, marginBottom: 12 }}>
            Previous requirements: <code style={styles.code}>{data.previous_requirements.join(", ")}</code>
          </p>
          <button
            style={{ ...styles.buttonDanger, ...(busy ? styles.buttonDisabled : {}) }}
            disabled={busy}
            onClick={() => trigger("rollback", "requirements")}
          >
            Roll back to previous requirements
          </button>
        </div>
      )}

      <div style={styles.card}>
        <h2 style={styles.h2}>Restart status</h2>
        {status && status.components.length === 0 ? (
          <p style={styles.muted}>No managed components found.</p>
        ) : (
          status && (
            <table style={styles.table}>
              <thead>
                <tr>
                  <th style={styles.th}>Component</th>
                  <th style={styles.th}>Kind</th>
                  <th style={{ ...styles.th, textAlign: "right" }}>Ready / Desired</th>
                  <th style={styles.th}>State</th>
                </tr>
              </thead>
              <tbody>
                {status.components.map((c) => (
                  <tr key={c.name}>
                    <td style={styles.td}>{c.component || c.name}</td>
                    <td style={styles.td}>{c.kind}</td>
                    <td style={styles.tdRight}>{c.ready} / {c.desired ?? "?"}</td>
                    <td style={styles.td}>{c.complete ? "✓ complete" : "… rolling"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}
        <p style={{ ...styles.muted, marginTop: 12, marginBottom: 0 }}>
          Rolling restart: {status?.in_progress ? "in progress" : "idle"}
        </p>
      </div>

      {pending && (
        <ConfirmModal pending={pending} busy={busy} onCancel={() => setPending(null)} onConfirm={confirm} />
      )}
    </div>
  );
}

function AddPackageForm({ busy, onSubmit }: { busy: boolean; onSubmit: (pkg: string) => void }) {
  const [pkg, setPkg] = useState("");
  const disabled = busy || !pkg;
  return (
    <div style={styles.row}>
      <input
        style={styles.input}
        placeholder="package==1.2.3"
        value={pkg}
        onChange={(e) => setPkg(e.target.value)}
      />
      <button style={{ ...styles.button, ...(disabled ? styles.buttonDisabled : {}) }} disabled={disabled} onClick={() => onSubmit(pkg)}>
        Add Package
      </button>
    </div>
  );
}

function PackageTable({
  packages,
  busy,
  onAction,
}: {
  packages: string[];
  busy: boolean;
  onAction: (op: "remove" | "update", payload: string) => void;
}) {
  if (packages.length === 0) {
    return <p style={styles.muted}>No packages installed.</p>;
  }
  return (
    <table style={styles.table}>
      <thead>
        <tr>
          <th style={styles.th}>Package</th>
          <th style={{ ...styles.th, textAlign: "right" }}>Actions</th>
        </tr>
      </thead>
      <tbody>
        {packages.map((pkg) => (
          <Row key={pkg} pkg={pkg} busy={busy} onAction={onAction} />
        ))}
      </tbody>
    </table>
  );
}

function Row({
  pkg,
  busy,
  onAction,
}: {
  pkg: string;
  busy: boolean;
  onAction: (op: "remove" | "update", payload: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [next, setNext] = useState(pkg);
  if (editing) {
    const saveDisabled = busy || !next || next === pkg;
    return (
      <tr>
        <td style={styles.td}>
          <input style={styles.input} value={next} onChange={(e) => setNext(e.target.value)} />
        </td>
        <td style={styles.tdRight}>
          <div style={{ ...styles.row, justifyContent: "flex-end" }}>
            <button
              style={{ ...styles.button, ...(saveDisabled ? styles.buttonDisabled : {}) }}
              disabled={saveDisabled}
              onClick={() => onAction("update", `${pkg}|${next}`)}
            >
              Save
            </button>
            <button style={styles.buttonGhost} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </td>
      </tr>
    );
  }
  return (
    <tr>
      <td style={styles.td}>{pkg}</td>
      <td style={styles.tdRight}>
        <div style={{ ...styles.row, justifyContent: "flex-end" }}>
          <button style={{ ...styles.buttonWarning, ...(busy ? styles.buttonDisabled : {}) }} disabled={busy} onClick={() => setEditing(true)}>
            Update
          </button>
          <button style={{ ...styles.buttonDanger, ...(busy ? styles.buttonDisabled : {}) }} disabled={busy} onClick={() => onAction("remove", pkg)}>
            Remove
          </button>
        </div>
      </td>
    </tr>
  );
}

function ConfirmModal({
  pending,
  busy,
  onCancel,
  onConfirm,
}: {
  pending: NonNullable<Pending>;
  busy: boolean;
  onCancel: () => void;
  onConfirm: (token: string) => void;
}) {
  const [token, setToken] = useState<string | null>(null);
  const [tokenError, setTokenError] = useState<string | null>(null);

  useEffect(() => {
    setToken(null);
    setTokenError(null);
    api
      .generateToken(pending.operation, pending.package)
      .then((r) => setToken(r.token))
      .catch((e) => setTokenError((e as Error).message));
  }, [pending]);

  const opLabel: Record<NonNullable<Pending>["operation"], string> = {
    add: "Add",
    remove: "Remove",
    update: "Update",
    rollback: "Roll back",
  };
  const pkgLabel =
    pending.operation === "update" ? pending.package.split("|").join(" → ") : pending.package;

  return (
    <div style={styles.backdrop}>
      <div style={styles.modal}>
        <h2 style={{ ...styles.h2, marginTop: 0 }}>
          Confirm {opLabel[pending.operation]}: <code style={styles.code}>{pkgLabel}</code>
        </h2>
        {tokenError && <div style={styles.error}>{tokenError}</div>}
        {token ? (
          <p style={styles.muted}>Token issued. Click Confirm to apply (rolling restart will trigger).</p>
        ) : (
          <p style={styles.muted}>Requesting token…</p>
        )}
        <div style={{ ...styles.row, justifyContent: "flex-end", marginTop: 16 }}>
          <button style={styles.buttonGhost} onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button
            style={{ ...styles.button, ...(!token || busy ? styles.buttonDisabled : {}) }}
            disabled={!token || busy}
            onClick={() => token && onConfirm(token)}
          >
            Confirm
          </button>
        </div>
      </div>
    </div>
  );
}
