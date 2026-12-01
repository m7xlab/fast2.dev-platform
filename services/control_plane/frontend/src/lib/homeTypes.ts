export type Severity = "bad" | "warn" | "info" | "good";
export type WidgetStatus = "ok" | "warn" | "bad" | "unknown";

export interface WidgetMeta {
  id: string;
  title: string;
  domain: string;
  kind: string;
  description: string;
  cost: boolean;
  link: string | null;
}

export interface WidgetRow {
  label: string;
  value: number | string | null;
  unit?: string;
  status?: WidgetStatus;
  hint?: string;
  link?: string | null;
}

export interface WidgetData {
  status: WidgetStatus;
  value: number | string | null;
  unit: string;
  caption: string;
  rows: WidgetRow[];
  series: { x: string; y: number; name: string }[];
  error?: boolean;
}

export interface Insight {
  id: string;
  type: string;
  domain: string;
  severity: Severity;
  title: string;
  detail: string;
  value: number | null;
  entity: string | null;
  link: string | null;
  watched?: boolean;
}

export interface WatchItem {
  type: string;
  id: string;
  label: string;
  domain?: string;
}

export interface HomeLayout {
  persona: string;
  detected_persona: string;
  personas: Record<string, string>;
  customized: boolean;
  widgets: string[];
  watchlist: WatchItem[];
  muted_insights: string[];
  last_seen_at: string | null;
}

export interface HomeFeed {
  layout: HomeLayout;
  summary: Record<Severity, number>;
  insights: Insight[];
  widgets: (WidgetMeta & { data: WidgetData })[];
  generated_at: string;
}

export interface HomeAdmin {
  widgets: (WidgetMeta & { enabled: boolean; available: boolean })[];
  personas: Record<string, string>;
  presets: Record<string, string[]>;
}
