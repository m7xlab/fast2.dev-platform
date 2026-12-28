import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type DragEndEvent,
} from "@dnd-kit/core";
import {
  SortableContext,
  arrayMove,
  rectSortingStrategy,
  sortableKeyboardCoordinates,
  useSortable,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import {
  ArrowUp,
  ArrowUpRight,
  ChevronDown,
  ChevronUp,
  Database,
  ExternalLink,
  Eye,
  EyeOff,
  GripVertical,
  LayoutGrid,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Workflow,
} from "lucide-react";
import { Button } from "@/components/Button";
import { Logo } from "@/components/Logo";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn, formatBytes, formatCompact, formatDurationSeconds } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

type Status = "ok" | "warn" | "bad" | "unknown";
type Size = "attention" | "kpi" | "md" | "full";

interface TileStat {
  label: string;
  value: number | string | null;
  unit: string;
  status: Status | "";
}

interface TileRow extends TileStat {
  hint: string;
}

interface Lane {
  label: string;
  kind: string;
  dest: string;
  rate: string;
  state: "flowing" | "idle" | "stopped" | "failed";
  speed: number;
  timeline?: { start: number; end: number; events: { at: number; state: "ok" | "failed" | "running" }[] };
}

const MARK: Record<"ok" | "failed" | "running", string> = {
  ok: "bg-emerald-600/80",
  failed: "bg-destructive",
  running: "bg-sky-500 f2-ping",
};

function Timeline({ t }: { t: NonNullable<Lane["timeline"]> }) {
  const span = Math.max(t.end - t.start, 1);
  const hours = [18, 12, 6];
  return (
    <div className="relative h-[30px] rounded-full border border-border/70">
      {hours.map((h) => (
        <span key={h} className="absolute top-1 bottom-1 w-px bg-border/60" style={{ left: `${100 - (h * 3600 * 100) / span}%` }} />
      ))}
      {t.events.map((e, i) => (
        <span
          key={i}
          title={`${e.state === "ok" ? "Synced" : e.state === "failed" ? "Failed" : "Running"} · ${new Date(e.at * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}`}
          className={cn("absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full", MARK[e.state])}
          style={{ left: `${Math.min(Math.max(((e.at - t.start) * 100) / span, 1.5), 98.5)}%` }}
        />
      ))}
    </div>
  );
}

interface TileData {
  status: Status;
  value: number | string | null;
  unit: string;
  caption: string;
  stats: TileStat[];
  series: { x: string; y: number }[];
  rows: TileRow[];
  lanes?: Lane[];
}

interface Tile {
  id: string;
  title: string;
  module: string;
  size: Size;
  description: string;
  path: string | null;
  admin_only: boolean;
  data: TileData | null;
  error: string | null;
  updated_at: string | null;
}

interface TilesResponse {
  order: string[];
  hidden: string[];
  customized: boolean;
  tiles: Tile[];
  server_time: string;
  grafana_url: string | null;
}

const TONE: Record<Status, { text: string; dot: string; chip: string; card: string; stroke: string; label: string }> = {
  ok: {
    text: "text-success",
    dot: "bg-success",
    chip: "bg-success/15 text-success",
    card: "border-border bg-card",
    stroke: "var(--success)",
    label: "Healthy",
  },
  warn: {
    text: "text-warning",
    dot: "bg-warning",
    chip: "bg-warning/15 text-warning",
    card: "border-warning/40 bg-warning/[0.05]",
    stroke: "var(--warning)",
    label: "Watch",
  },
  bad: {
    text: "text-destructive",
    dot: "bg-destructive",
    chip: "bg-destructive/15 text-destructive",
    card: "border-destructive/50 bg-gradient-to-br from-destructive/[0.12] via-card to-card",
    stroke: "var(--destructive)",
    label: "Act now",
  },
  unknown: {
    text: "text-muted-foreground",
    dot: "bg-muted-foreground/40",
    chip: "bg-muted text-muted-foreground",
    card: "border-border bg-card",
    stroke: "var(--muted-foreground)",
    label: "No data",
  },
};

const SPAN: Record<Size, string> = {
  attention: "col-span-full",
  kpi: "col-span-1 md:col-span-2",
  md: "col-span-2 md:col-span-3 xl:col-span-5",
  full: "col-span-full",
};

function useGreeting(): string {
  const h = new Date().getHours();
  if (h < 5) return "Working late";
  if (h < 12) return "Good morning";
  if (h < 18) return "Good afternoon";
  return "Good evening";
}

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

/** 0 → 1 with an ease-out once data first arrives; 1 at once when reduced motion is on. */
function useIntro(ready: boolean, ms = 1400): number {
  const [t, setT] = useState(0);
  const started = useRef(false);
  useEffect(() => {
    if (!ready || started.current) return;
    started.current = true;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setT(1);
      return;
    }
    const start = performance.now();
    let raf = 0;
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / ms);
      setT(1 - Math.pow(1 - p, 3));
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [ready, ms]);
  return t;
}

function ago(iso: string | null, now: number): string {
  if (!iso) return "waiting for data";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  return s < 60 ? `updated ${s}s ago` : `updated ${Math.round(s / 60)}m ago`;
}

function fmt(value: number | string | null | undefined, unit: string, t = 1): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  const v = value * t;
  switch (unit) {
    case "%":
      return `${value % 1 === 0 ? Math.round(v) : v.toFixed(value >= 99.5 && value < 100 ? 2 : 1)}%`;
    case "bytes":
      return formatBytes(v);
    case "seconds":
      return formatDurationSeconds(v);
    case "rows/s":
      return v.toFixed(1);
    default:
      return Number.isInteger(value) ? (v >= 10_000 ? formatCompact(v) : Math.round(v).toLocaleString()) : v.toFixed(1);
  }
}

function Gauge({ value, status, t, size = 76 }: { value: number | null; status: Status; t: number; size?: number }) {
  const r = 36;
  const c = 2 * Math.PI * r;
  const pct = value == null ? 0 : Math.max(0, Math.min(100, value)) / 100;
  return (
    <svg viewBox="0 0 88 88" style={{ width: size, height: size }} className="shrink-0" aria-hidden>
      <circle cx="44" cy="44" r={r} fill="none" stroke="var(--border)" strokeWidth="8" />
      <circle
        cx="44"
        cy="44"
        r={r}
        fill="none"
        stroke={TONE[status].stroke}
        strokeWidth="8"
        strokeLinecap="round"
        strokeDasharray={`${c * pct * t} ${c}`}
        transform="rotate(-90 44 44)"
      />
    </svg>
  );
}

function Bars({ series, t, unit }: { series: { x: string; y: number }[]; t: number; unit: string }) {
  if (!series.length) return <div className="h-7" />;
  const max = Math.max(...series.map((p) => p.y), unit === "%" ? 100 : 1);
  return (
    <div className="flex h-7 items-end gap-[3px]" aria-hidden>
      {series.map((p) => (
        <span
          key={p.x}
          title={`${p.x}: ${fmt(p.y, unit)}`}
          className={cn("flex-1 rounded-t-[3px]", unit === "%" && p.y < 95 ? "bg-destructive/80" : "bg-primary/55")}
          style={{ height: `${Math.max(10, (p.y / max) * 100 * t)}%` }}
        />
      ))}
    </div>
  );
}

function Meter({ pct, tone, t }: { pct: number; tone: Status; t: number }) {
  return (
    <div className="h-2 overflow-hidden rounded-full bg-muted">
      <div
        className={cn("h-full rounded-full", TONE[tone].dot)}
        style={{ width: `${Math.max(0, Math.min(100, pct)) * t}%` }}
      />
    </div>
  );
}

function Shell({
  tile,
  now,
  editing,
  hidden,
  onToggle,
  draggable = true,
  className,
  children,
}: {
  tile: Tile;
  now: number;
  editing: boolean;
  hidden: boolean;
  onToggle: () => void;
  draggable?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: tile.id,
    disabled: !editing || !draggable,
  });
  const status: Status = tile.data?.status ?? "unknown";
  return (
    <section
      ref={draggable ? setNodeRef : undefined}
      style={draggable ? { transform: CSS.Transform.toString(transform), transition } : undefined}
      className={cn(
        "group relative flex min-w-0 flex-col overflow-hidden rounded-[24px] border p-5 transition-colors",
        TONE[status].card,
        isDragging && "z-10 shadow-xl ring-2 ring-primary/40",
        editing && hidden && "opacity-45",
        className,
      )}
    >
      <header className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          {editing && draggable && (
            <button
              type="button"
              className="-ml-1 cursor-grab touch-none rounded p-1 text-muted-foreground hover:bg-muted active:cursor-grabbing"
              aria-label={`Move ${tile.title}`}
              {...attributes}
              {...listeners}
            >
              <GripVertical className="h-4 w-4" />
            </button>
          )}
          <h3 className="truncate text-[14px] font-semibold tracking-tight" title={tile.description}>
            {tile.title}
          </h3>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {tile.size === "kpi" && tile.data && (
            <span className={cn("rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider", TONE[status].chip)}>
              {TONE[status].label}
            </span>
          )}
          {editing ? (
            <button
              type="button"
              onClick={onToggle}
              className="rounded-full p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
              aria-label={hidden ? `Show ${tile.title}` : `Hide ${tile.title}`}
              title={hidden ? "Show on my landing page" : "Hide from my landing page"}
            >
              {hidden ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          ) : (
            tile.path && (
              <Link
                to={tile.path}
                className="rounded-full p-1 text-muted-foreground opacity-0 transition-opacity hover:text-foreground focus:opacity-100 group-hover:opacity-100"
                aria-label={`Open ${tile.title}`}
              >
                <ArrowUpRight className="h-4 w-4" />
              </Link>
            )
          )}
        </div>
      </header>
      {tile.data ? (
        children
      ) : (
        <div className="mt-4 space-y-3">
          <div className="h-8 w-28 animate-pulse rounded bg-muted" />
          <div className="h-3 w-40 animate-pulse rounded bg-muted" />
          {tile.error && <p className="text-[12px] text-muted-foreground">{tile.error}</p>}
        </div>
      )}
      <footer className="mt-auto pt-3 text-[11px] text-muted-foreground/80">
        {tile.error && tile.data ? "Showing last known values · " : ""}
        {ago(tile.updated_at, now)}
      </footer>
    </section>
  );
}

function StatGrid({ stats, t, cols = 3 }: { stats: TileStat[]; t: number; cols?: number }) {
  if (!stats.length) return null;
  return (
    <dl className={cn("mt-4 grid gap-x-4 gap-y-2.5", cols === 4 ? "grid-cols-2 sm:grid-cols-4" : "grid-cols-2 sm:grid-cols-3")}>
      {stats.map((s) => (
        <div key={s.label} className="min-w-0">
          <dt className="truncate text-[11px] text-muted-foreground">{s.label}</dt>
          <dd
            className={cn(
              "text-[15px] font-semibold tabular-nums",
              s.status === "bad" && "text-destructive",
              s.status === "warn" && "text-warning",
            )}
          >
            {fmt(s.value, s.unit, typeof s.value === "number" ? t : 1)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function KpiBody({ d, t }: { d: TileData; t: number }) {
  const ratio = d.unit === "%" && typeof d.value === "number";
  const foot = d.stats.slice(0, 2).map((s) => `${fmt(s.value, s.unit)} ${s.label.toLowerCase()}`).join(" · ");
  return (
    <>
      <div className="mt-3 flex items-center gap-3">
        {ratio && <Gauge value={d.value as number} status={d.status} t={t} size={68} />}
        <div className="min-w-0">
          <div className={cn("text-[28px] font-bold leading-none tracking-[-0.03em] tabular-nums", d.status === "bad" && "text-destructive")}>
            {fmt(d.value, d.unit, t)}
          </div>
          <div className="mt-1.5 text-[12px] leading-snug text-muted-foreground">{d.caption}</div>
        </div>
      </div>
      <div className="mt-3">
        <Bars series={d.series} t={t} unit={d.unit} />
      </div>
      {foot && <div className="mt-2 truncate text-[12px] text-muted-foreground" title={foot}>{foot}</div>}
    </>
  );
}

function AttentionBody({ d, t }: { d: TileData; t: number }) {
  const firing = typeof d.value === "number" && d.value > 0;
  return (
    <>
      <div className="mt-3 flex items-baseline gap-3">
        <span className={cn("text-[44px] font-bold leading-none tracking-[-0.03em] tabular-nums", firing ? TONE[d.status].text : "text-success")}>
          {fmt(d.value, "", t)}
        </span>
        <span className="text-[13px] text-muted-foreground">
          {d.caption}
          {d.stats.length > 1 && ` · ${d.stats[0].value} critical · ${d.stats[1].value} warning`}
        </span>
      </div>
      <ul className="mt-4 flex flex-col gap-2">
        {d.rows.map((r, i) => (
          <li
            key={`${r.label}-${i}`}
            title={r.hint}
            className="flex items-center gap-2.5 rounded-xl border border-border/60 bg-foreground/[0.03] px-3 py-2.5"
          >
            <span className={cn("h-2 w-2 shrink-0 rounded-[2px]", TONE[(r.status as Status) || "warn"].dot)} />
            <span className="min-w-0 flex-1 truncate text-[13px]">{r.label}</span>
            <span className="shrink-0 font-mono text-[11px] text-muted-foreground">{r.value}</span>
          </li>
        ))}
        {!firing && <li className="text-[13px] text-muted-foreground">Nothing needs you right now.</li>}
      </ul>
    </>
  );
}

const LANE: Record<Lane["state"], { track: string; dot: string; text: string; dots: number }> = {
  flowing: { track: "border-primary/30 bg-primary/[0.07]", dot: "bg-primary", text: "text-primary", dots: 9 },
  idle: { track: "border-info/25 bg-info/[0.05]", dot: "bg-info/70", text: "text-muted-foreground", dots: 2 },
  stopped: { track: "border-border bg-foreground/[0.02]", dot: "", text: "text-muted-foreground", dots: 0 },
  failed: { track: "border-destructive/50 bg-destructive/[0.08]", dot: "bg-destructive", text: "text-destructive", dots: 0 },
};

const COLLAPSED_ROWS = 5;

function useExpandable<T>(items: T[], limit = COLLAPSED_ROWS) {
  const [expanded, setExpanded] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const [floating, setFloating] = useState(false);
  const canExpand = items.length > limit;
  const open = expanded && canExpand;

  useEffect(() => {
    if (!open || !anchor.current || !bottom.current) {
      setFloating(false);
      return;
    }
    const seen = { top: true, bottom: true };
    const update = () => setFloating(!seen.top && !seen.bottom);
    const observer = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (e.target === anchor.current) seen.top = e.isIntersecting;
        if (e.target === bottom.current) seen.bottom = e.isIntersecting;
      }
      update();
    });
    observer.observe(anchor.current);
    observer.observe(bottom.current);
    return () => observer.disconnect();
  }, [open]);

  const toTop = () => anchor.current?.closest("section")?.scrollIntoView({ behavior: "smooth", block: "start" });
  const toggle = () => {
    if (open) toTop();
    setExpanded(!open);
  };
  return { shown: open ? items : items.slice(0, limit), total: items.length, canExpand, open, floating, anchor, bottom, toggle, toTop };
}

type Expandable = ReturnType<typeof useExpandable>;

const PILL = "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[12px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground";

function ExpandBar({ x, noun }: { x: Expandable; noun: string }) {
  if (!x.canExpand) return <div ref={x.bottom} />;
  return (
    <>
      <div ref={x.bottom} className="mt-3 flex items-center justify-between gap-2">
        <button type="button" onClick={x.toggle} aria-expanded={x.open} className={cn(PILL, "-ml-2.5")}>
          {x.open ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          {x.open ? `Show top ${COLLAPSED_ROWS}` : `Show all ${x.total} ${noun}`}
        </button>
        {x.open && (
          <button type="button" onClick={x.toTop} className={cn(PILL, "-mr-2.5")}>
            <ArrowUp className="h-3.5 w-3.5" />
            Back to top
          </button>
        )}
      </div>
      {x.floating && (
        <div className="fixed bottom-6 right-6 z-30 flex items-center gap-1 rounded-full border bg-background/90 p-1 shadow-lg backdrop-blur">
          <button type="button" onClick={x.toTop} className={PILL}>
            <ArrowUp className="h-3.5 w-3.5" />
            Back to top
          </button>
          <button type="button" onClick={x.toggle} className={PILL}>
            <ChevronUp className="h-3.5 w-3.5" />
            Show top {COLLAPSED_ROWS}
          </button>
        </div>
      )}
    </>
  );
}

function FlowBody({ d, t }: { d: TileData; t: number }) {
  const x = useExpandable(d.lanes ?? []);
  return (
    <>
      <div className="mt-1 flex flex-wrap items-end justify-between gap-4">
        <p className="text-[13px] text-muted-foreground">Replication: each dot is a sync in the last 24 hours. Streaming: dots move while rows flow.</p>
        <div className="flex flex-wrap gap-6">
          {d.stats.map((s) => (
            <div key={s.label} className="flex flex-col">
              <span className="text-[11px] uppercase tracking-wider text-muted-foreground">{s.label}</span>
              <span className="text-[22px] font-bold tracking-[-0.02em] tabular-nums">{fmt(s.value, s.unit, t)}</span>
            </div>
          ))}
        </div>
      </div>
      <div ref={x.anchor} />
      <div className="mt-5 flex flex-col gap-3">
        {x.shown.map((l) => {
          const style = LANE[l.state];
          const duration = `${(5.5 - 3.5 * l.speed).toFixed(1)}s`;
          return (
            <div key={`${l.kind}-${l.label}`} className="grid grid-cols-[minmax(110px,190px)_1fr] items-center gap-3 sm:grid-cols-[minmax(120px,200px)_1fr_minmax(96px,150px)] sm:gap-4">
              <div className="min-w-0">
                <div className="truncate text-[13px] font-semibold" title={l.label}>{l.label}</div>
                <div className="truncate text-[11px] text-muted-foreground">{l.kind}</div>
              </div>
              {l.timeline ? <Timeline t={l.timeline} /> : (
              <div className={cn("relative h-[30px] overflow-hidden rounded-full border", style.track)}>
                {l.state === "flowing" && <div className="f2-shine" />}
                {Array.from({ length: style.dots }).map((_, i) => (
                  <span
                    key={i}
                    className={cn("f2-dot", style.dot)}
                    style={{ animationDuration: duration, animationDelay: `-${((i * 2.6) / style.dots).toFixed(2)}s` }}
                  />
                ))}
                {l.state === "failed" && (
                  <span className="f2-ping absolute left-1/2 top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-destructive" />
                )}
              </div>)}
              <div className="col-span-2 flex justify-between gap-2 sm:col-span-1 sm:flex-col sm:text-right">
                <span className={cn("text-[13px] font-semibold tabular-nums", style.text)}>{l.rate}</span>
                <span className="text-[11px] text-muted-foreground">→ {l.dest}</span>
              </div>
            </div>
          );
        })}
        {!(d.lanes ?? []).length && <p className="text-[13px] text-muted-foreground">No pipelines or syncs this month yet.</p>}
      </div>
      {(d.lanes ?? []).some((l) => l.timeline) && (
        <div className="mt-2 hidden grid-cols-[minmax(120px,200px)_1fr_minmax(96px,150px)] gap-4 sm:grid">
          <span />
          <div className="flex justify-between text-[11px] text-muted-foreground tabular-nums">
            <span>24 h ago</span><span>18 h</span><span>12 h</span><span>6 h</span><span>now</span>
          </div>
          <span />
        </div>
      )}
      <ExpandBar x={x} noun="lanes" />
    </>
  );
}

function AreaBody({ d, t }: { d: TileData; t: number }) {
  const pts = d.series;
  const peak = Math.max(...pts.map((p) => p.y), 1);
  const coords = pts.map((p, i) => [pts.length > 1 ? (i * 400) / (pts.length - 1) : 200, 130 - (p.y / peak) * 115 * t]);
  const line = coords.length ? "M" + coords.map((c) => `${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(" L") : "";
  return (
    <>
      <div className="mt-3 flex items-baseline gap-2">
        <span className="text-[28px] font-bold tracking-[-0.03em] tabular-nums">{fmt(d.value, d.unit, t)}</span>
        <span className="text-[12px] text-muted-foreground">{d.caption}</span>
      </div>
      {coords.length > 1 && (
        <svg viewBox="0 0 400 140" preserveAspectRatio="none" className="mt-3 h-[130px] w-full" role="img" aria-label="Bytes per day this month">
          <defs>
            <linearGradient id="f2-area" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--primary)" stopOpacity="0.45" />
              <stop offset="100%" stopColor="var(--primary)" stopOpacity="0" />
            </linearGradient>
          </defs>
          <path d={`${line} L400,140 L0,140 Z`} fill="url(#f2-area)" />
          <path d={line} fill="none" stroke="var(--primary)" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
        </svg>
      )}
      {coords.length > 1 && (
        <div className="flex justify-between font-mono text-[11px] text-muted-foreground">
          <span>{pts[0].x}</span>
          <span>{pts[pts.length - 1].x}</span>
        </div>
      )}
      <StatGrid stats={d.stats} t={t} />
    </>
  );
}

function RowBarsBody({ d, t, mono, noun }: { d: TileData; t: number; mono?: boolean; noun?: string }) {
  const x = useExpandable(noun ? d.rows : []);
  const rows = noun ? x.shown : d.rows;
  const numeric = d.rows.filter((r) => typeof r.value === "number") as (TileRow & { value: number })[];
  const max = d.rows.some((r) => r.unit === "%") ? 100 : Math.max(...numeric.map((r) => r.value), 1);
  return (
    <>
      {d.value !== null && (
        <div className="mt-3 flex items-center gap-3">
          {d.unit === "%" && typeof d.value === "number" && <Gauge value={d.value} status={d.status} t={t} size={56} />}
          <div>
            <div className={cn("text-[26px] font-bold tracking-[-0.03em] tabular-nums", d.status === "bad" && "text-destructive")}>
              {fmt(d.value, d.unit, t)}
            </div>
            <div className="text-[12px] text-muted-foreground">{d.caption}</div>
          </div>
        </div>
      )}
      {d.value === null && <div className="mt-1 text-[12px] text-muted-foreground">{d.caption}</div>}
      <div ref={x.anchor} />
      <ul className="mt-4 flex flex-col gap-3">
        {rows.map((r, i) => {
          const pct = typeof r.value === "number" ? (r.value / max) * 100 : 0;
          const tone: Status = (r.status as Status) || "ok";
          return (
            <li key={`${r.label}-${r.hint}-${i}`} className="flex flex-col gap-1.5" title={r.hint}>
              <div className="flex items-baseline justify-between gap-3 text-[13px]">
                <span className={cn("min-w-0 truncate", mono && "font-mono text-[12px]")}>{r.label}</span>
                <span className={cn("shrink-0 font-semibold tabular-nums", r.status && TONE[tone].text)}>
                  {r.unit === "%" && r.hint ? `${r.hint.replace(" runs passed", "")} · ` : ""}
                  {r.value === null ? "no runs" : fmt(r.value, r.unit)}
                </span>
              </div>
              <Meter pct={pct} tone={r.status ? tone : "ok"} t={t} />
            </li>
          );
        })}
      </ul>
      {noun && <ExpandBar x={x} noun={noun} />}
      <StatGrid stats={d.stats} t={t} />
    </>
  );
}

const LEADER_MODES = [
  { key: "largest", label: "Volume" },
  { key: "slowest", label: "Sync time" },
] as const;

function LeadersBody({ d, t }: { d: TileData; t: number }) {
  const [mode, setMode] = useState<(typeof LEADER_MODES)[number]["key"]>("largest");
  const rows = useMemo(() => d.rows.filter((r) => r.hint === mode), [d.rows, mode]);
  return (
    <>
      <div className="mt-2 inline-flex self-start rounded-full bg-muted p-0.5" role="tablist" aria-label="Rank connections by">
        {LEADER_MODES.map((m) => (
          <button
            key={m.key}
            type="button"
            role="tab"
            aria-selected={mode === m.key}
            onClick={() => setMode(m.key)}
            className={cn(
              "rounded-full px-3 py-1 text-[12px] font-medium transition-colors",
              mode === m.key ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {m.label}
          </button>
        ))}
      </div>
      <RowBarsBody key={mode} d={{ ...d, rows }} t={t} noun="connections" />
    </>
  );
}

function UsageBody({ d, t }: { d: TileData; t: number }) {
  const people = d.stats.filter((s) => s.label.startsWith("Active") || s.label.startsWith("Data Modeling"));
  const max = Math.max(...people.map((s) => Number(s.value) || 0), 1);
  return (
    <>
      <div className="mt-3 flex items-center gap-3">
        <span className="f2-breathe h-2.5 w-2.5 rounded-full bg-success" />
        <span className="text-[36px] font-bold leading-none tracking-[-0.03em] tabular-nums">{fmt(d.value, "", t)}</span>
        <span className="text-[13px] text-muted-foreground">{d.caption.toLowerCase()}</span>
      </div>
      <div className="mt-4 grid grid-cols-4 gap-3">
        {people.map((s) => (
          <div key={s.label} className="flex flex-col items-center gap-1.5">
            <div className="flex h-[72px] w-full items-end overflow-hidden rounded-xl bg-muted">
              <div
                className="w-full bg-gradient-to-b from-primary/80 to-primary/40"
                style={{ height: `${Math.max(4, ((Number(s.value) || 0) / max) * 100 * t)}%` }}
              />
            </div>
            <span className="text-[15px] font-semibold tabular-nums">{fmt(s.value, "", t)}</span>
            <span className="text-center text-[11px] leading-tight text-muted-foreground">{s.label.replace("Active ", "")}</span>
          </div>
        ))}
      </div>
      <StatGrid stats={d.stats.filter((s) => !people.includes(s))} t={t} />
    </>
  );
}

function GenericBody({ d, t }: { d: TileData; t: number }) {
  return (
    <>
      <div className="mt-3 flex items-baseline gap-2">
        <span className={cn("text-[28px] font-bold tracking-[-0.03em] tabular-nums", d.status === "bad" && "text-destructive")}>
          {fmt(d.value, d.unit, t)}
        </span>
        <span className="text-[12px] text-muted-foreground">{d.caption}</span>
      </div>
      <StatGrid stats={d.stats} t={t} />
    </>
  );
}

function TileBody({ tile, t }: { tile: Tile; t: number }) {
  const d = tile.data!;
  if (tile.size === "attention") return <AttentionBody d={d} t={t} />;
  if (tile.size === "kpi") return <KpiBody d={d} t={t} />;
  switch (tile.id) {
    case "flow":
      return <FlowBody d={d} t={t} />;
    case "volume":
      return <AreaBody d={d} t={t} />;
    case "usage":
      return <UsageBody d={d} t={t} />;
    case "slow_tasks":
      return <RowBarsBody d={d} t={t} mono noun="tasks" />;
    case "replication_top":
      return <LeadersBody d={d} t={t} />;
    case "cicd":
      return <RowBarsBody d={d} t={t} />;
    default:
      return <GenericBody d={d} t={t} />;
  }
}

export function Home() {
  const { user } = useAuth();
  const greeting = useGreeting();
  const queryClient = useQueryClient();
  const now = useNow(5_000);
  const [editing, setEditing] = useState(false);
  const [draftOrder, setDraftOrder] = useState<string[]>([]);
  const [draftHidden, setDraftHidden] = useState<string[]>([]);

  const tilesQuery = useQuery({
    queryKey: ["home-tiles"],
    queryFn: () => api.get<TilesResponse>("/api/home/tiles"),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    staleTime: 10_000,
  });
  const t = useIntro(!!tilesQuery.data);

  const save = useMutation({
    mutationFn: (body: { order: string[]; hidden: string[] }) => api.put("/api/home/layout", body),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["home-tiles"] });
      setEditing(false);
      toast.success("Your landing page layout is saved");
    },
    onError: (err: Error) => toast.error(`Could not save: ${err.message}`),
  });
  const reset = useMutation({
    mutationFn: () => api.post("/api/home/layout/reset"),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["home-tiles"] });
      setEditing(false);
      toast.success("Default layout restored");
    },
  });

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const data = tilesQuery.data;
  const byId = useMemo(() => new Map((data?.tiles ?? []).map((tile) => [tile.id, tile])), [data]);
  const order = editing ? draftOrder : data?.order ?? [];
  const hidden = editing ? draftHidden : data?.hidden ?? [];
  const attention = byId.get("alerts");
  const showAttention = !!attention && (editing || !hidden.includes("alerts"));
  const grid = order.filter((id) => id !== "alerts" && byId.has(id) && (editing || !hidden.includes(id)));

  const counts = useMemo(() => {
    const visible = (data?.tiles ?? []).filter((tile) => !(data?.hidden ?? []).includes(tile.id));
    return {
      bad: visible.filter((tile) => tile.data?.status === "bad"),
      warn: visible.filter((tile) => tile.data?.status === "warn"),
    };
  }, [data]);

  function startEditing() {
    setDraftOrder(data?.order ?? []);
    setDraftHidden(data?.hidden ?? []);
    setEditing(true);
  }
  function toggle(id: string) {
    setDraftHidden((h) => (h.includes(id) ? h.filter((x) => x !== id) : [...h, id]));
  }
  function onDragEnd(event: DragEndEvent) {
    const { active, over } = event;
    if (!over || active.id === over.id) return;
    setDraftOrder((items) => arrayMove(items, items.indexOf(String(active.id)), items.indexOf(String(over.id))));
  }

  const first = user?.first_name;
  const verdict = tilesQuery.isLoading
    ? "Reading live telemetry…"
    : counts.bad.length
      ? `Action needed: ${counts.bad.map((tile) => tile.title).join(", ")}.`
      : counts.warn.length
        ? `Keep an eye on ${counts.warn.map((tile) => tile.title).join(", ")}.`
        : "All systems are healthy.";

  return (
    <div className="mx-auto max-w-[1360px] space-y-4 px-4 py-8 sm:px-6 lg:px-8">
      <div className={cn("grid grid-cols-1 gap-4", showAttention && "lg:grid-cols-10")}>
        <section
          className={cn(
            "relative overflow-hidden rounded-[24px] border border-border bg-gradient-to-br from-card via-card to-muted/40 p-8",
            showAttention && "lg:col-span-6",
          )}
        >
          <div aria-hidden className="pointer-events-none absolute -right-12 -top-16 h-64 w-64 opacity-[0.18]">
            <Logo size={256} />
          </div>
          <div className="relative">
            <div className="flex items-center gap-2 text-xs uppercase tracking-wider text-muted-foreground">
              <Sparkles className="h-3.5 w-3.5 text-primary" />
              {greeting}
            </div>
            <h1 className="mt-2 text-3xl font-semibold tracking-tight">
              {first ? `Welcome back, ${first}.` : "Welcome to fast2.dev."}
            </h1>
            <p className="mt-1 max-w-2xl text-sm text-muted-foreground">
              Everything the platform is doing today and this month, live. Grafana is there for the deep dive.
            </p>
            <div className="mt-5 flex flex-wrap items-center gap-2">
              <Link
                to="/dbt"
                className="inline-flex h-9 items-center gap-1.5 rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:opacity-90"
              >
                <Workflow className="h-4 w-4" />
                Create dbt project
              </Link>
              <Link
                to="/data-quality"
                className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border bg-card px-3 text-sm font-medium hover:bg-muted"
              >
                <ShieldCheck className="h-4 w-4" />
                Run quality check
              </Link>
              <Link
                to="/data-catalog"
                className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border bg-card px-3 text-sm font-medium hover:bg-muted"
              >
                <Database className="h-4 w-4" />
                Open catalog
              </Link>
              {data?.grafana_url && (
                <a
                  href={data.grafana_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex h-9 items-center gap-1.5 rounded-md border border-border bg-card px-3 text-sm font-medium hover:bg-muted"
                >
                  <ExternalLink className="h-4 w-4" />
                  Open Grafana
                </a>
              )}
            </div>
            <p
              className={cn(
                "mt-4 flex max-w-2xl items-center gap-2 text-[13px]",
                counts.bad.length ? "font-medium text-destructive" : "text-muted-foreground",
              )}
            >
              {!tilesQuery.isLoading && (
                <span
                  className={cn(
                    "h-2 w-2 shrink-0 rounded-full",
                    counts.bad.length ? "f2-ping bg-destructive" : counts.warn.length ? "bg-warning" : "bg-success",
                  )}
                />
              )}
              {verdict}
            </p>
          </div>
        </section>

        {showAttention && attention && (
          <Shell
            tile={attention}
            now={now}
            editing={editing}
            hidden={hidden.includes("alerts")}
            onToggle={() => toggle("alerts")}
            draggable={false}
            className="lg:col-span-4"
          >
            <TileBody tile={attention} t={t} />
          </Shell>
        )}
      </div>

      <div className="flex flex-col gap-3 pt-2 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-[13px] text-muted-foreground">
          {editing
            ? "Drag blocks to reorder them. Use the eye to show or hide a block."
            : "Live view of the platform. Red means act now."}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {editing ? (
            <>
              <Button variant="ghost" size="sm" onClick={() => reset.mutate()} disabled={reset.isPending}>
                <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
                Reset
              </Button>
              <Button variant="outline" size="sm" onClick={() => setEditing(false)}>
                Cancel
              </Button>
              <Button size="sm" onClick={() => save.mutate({ order: draftOrder, hidden: draftHidden })} disabled={save.isPending}>
                Save layout
              </Button>
            </>
          ) : (
            <Button variant="outline" size="sm" onClick={startEditing} disabled={!data}>
              <LayoutGrid className="mr-1.5 h-3.5 w-3.5" />
              Edit layout
            </Button>
          )}
        </div>
      </div>

      {tilesQuery.error && (
        <p className="rounded-[24px] border border-destructive/40 bg-card px-6 py-5 text-sm text-destructive">
          {(tilesQuery.error as Error).message}
        </p>
      )}

      {tilesQuery.isLoading && (
        <div className="grid grid-cols-2 gap-4 md:grid-cols-6 xl:grid-cols-10">
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="col-span-1 h-[200px] animate-pulse rounded-[24px] bg-muted md:col-span-2" />
          ))}
          <div className="col-span-full h-[220px] animate-pulse rounded-[24px] bg-muted" />
        </div>
      )}

      {data && grid.length === 0 && !editing && (
        <div className="rounded-[24px] border border-border bg-card px-6 py-10 text-center text-sm text-muted-foreground">
          All blocks are hidden.{" "}
          <button type="button" className="font-medium text-foreground underline" onClick={startEditing}>
            Edit layout
          </button>{" "}
          to bring them back.
        </div>
      )}

      <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
        <SortableContext items={grid} strategy={rectSortingStrategy}>
          <div className="grid grid-flow-row-dense grid-cols-2 gap-4 md:grid-cols-6 xl:grid-cols-10">
            {grid.map((id) => {
              const tile = byId.get(id)!;
              return (
                <Shell
                  key={id}
                  tile={tile}
                  now={now}
                  editing={editing}
                  hidden={hidden.includes(id)}
                  onToggle={() => toggle(id)}
                  className={SPAN[tile.size] ?? SPAN.md}
                >
                  <TileBody tile={tile} t={t} />
                </Shell>
              );
            })}
          </div>
        </SortableContext>
      </DndContext>
    </div>
  );
}
