import { create } from "zustand";

export type ThemePreference = "light" | "dark" | "system";
export type EffectiveTheme = "light" | "dark";

interface UiState {
  /**
   * User-chosen theme preference (light/dark/system).
   * Persisted via PATCH /api/profile under the ``theme_preference`` key.
   */
  themePreference: ThemePreference;
  /**
   * The actually-applied theme (``light`` or ``dark``). Derived
   * from ``themePreference`` and the OS ``prefers-color-scheme`` media
   * query. We keep this as its own store field so the React tree can
   * subscribe to OS preference flips without re-rendering the whole
   * ``ui`` store.
   */
  effectiveTheme: EffectiveTheme;
  /**
   * Currently-selected brand color tone (mist / paper / …).
   * Kept separate from the light/dark dimension so a user can pick
   * ``mist`` and then independently toggle light ↔ dark.
   */
  tone: string;
  sidebarCollapsed: boolean;
  /** True when the backend has DISABLE_AUTH_FOR_DEV on. */
  authBypass: boolean;
  /** What ``/api/configuration`` reports for ``app.env``. */
  appEnv: string;
  /**
   * True once ``/api/configuration`` has been fetched and
   * ``authBypass`` is known. AuthGate blocks rendering until this is
   * set so it doesn't redirect to /login before the bypass flag is read.
   */
  authResolved: boolean;
  setThemePreference: (p: ThemePreference) => void;
  setTone: (t: string) => void;
  /**
   * Apply the currently-resolved preference to the document.
   * Computes the effective theme (resolves ``system`` to OS preference)
   * and writes the ``data-theme`` attribute as ``<tone>-<effective>``.
   */
  applyEffectiveTheme: () => void;
  toggleSidebar: () => void;
  setSidebarCollapsed: (v: boolean) => void;
  setAuthBypass: (v: boolean) => void;
  setAppEnv: (v: string) => void;
  setAuthResolved: (v: boolean) => void;
}

function readToneFromDom(): string {
  if (typeof document === "undefined") return "mist";
  const attr = document.documentElement.getAttribute("data-tone");
  if (attr) return attr;
  // Back-compat: the data-theme used to be the tone name
  // (e.g. "mist"). If the existing attribute is one of the legacy tones
  // we keep it and derive the light/dark dim from the suffix-less form.
  const legacy = document.documentElement.getAttribute("data-theme");
  if (
    legacy &&
    [
      "mist",
      "paper",
      "slate",
      "bone",
      "sand",
      "ink",
      "charcoal",
      "midnight",
      "forest",
      "deep",
    ].includes(legacy)
  ) {
    return legacy;
  }
  return "mist";
}

function resolveEffectiveTheme(p: ThemePreference): EffectiveTheme {
  if (p === "dark") return "dark";
  if (p === "light") return "light";
  // system
  if (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
  ) {
    return "dark";
  }
  return "light";
}

function readPreferenceFromStorage(): ThemePreference {
  if (typeof window === "undefined") return "system";
  try {
    const v = window.localStorage.getItem("f2d.themePreference");
    if (v === "light" || v === "dark" || v === "system") return v;
  } catch {
    /* ignore */
  }
  return "system";
}

const initialTone = readToneFromDom();
const initialPreference = readPreferenceFromStorage();
const initialEffective = resolveEffectiveTheme(initialPreference);

export const useUi = create<UiState>((set, get) => ({
  themePreference: initialPreference,
  effectiveTheme: initialEffective,
  tone: initialTone,
  sidebarCollapsed: false,
  authBypass: false,
  appEnv: "",
  authResolved: false,
  setThemePreference: (p) => {
    const eff = resolveEffectiveTheme(p);
    document.documentElement.setAttribute(
      "data-theme",
      `${get().tone}-${eff}`,
    );
    try {
      window.localStorage.setItem("f2d.themePreference", p);
    } catch {
      /* ignore */
    }
    set({ themePreference: p, effectiveTheme: eff });
  },
  setTone: (t) => {
    const eff = get().effectiveTheme;
    document.documentElement.setAttribute("data-theme", `${t}-${eff}`);
    try {
      window.localStorage.setItem("f2d.tone", t);
    } catch {
      /* ignore */
    }
    set({ tone: t });
  },
  applyEffectiveTheme: () => {
    const { themePreference, tone } = get();
    const eff = resolveEffectiveTheme(themePreference);
    document.documentElement.setAttribute("data-theme", `${tone}-${eff}`);
    set({ effectiveTheme: eff });
  },
  toggleSidebar: () =>
    set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
  setSidebarCollapsed: (v) => set({ sidebarCollapsed: v }),
  setAuthBypass: (v) => set({ authBypass: v }),
  setAppEnv: (v) => set({ appEnv: v }),
  setAuthResolved: (v) => set({ authResolved: v }),
}));
