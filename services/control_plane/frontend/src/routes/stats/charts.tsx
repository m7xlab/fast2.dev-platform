import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { compactMoney, day, money, num, type Row } from "./finops";
import { Legend, OTHER, SERIES } from "./parts";

const axis = { fontSize: 11, fill: "var(--muted-foreground)" };
const grid = { stroke: "var(--border)", strokeDasharray: "0", vertical: false } as const;
const tooltipStyle = {
  background: "var(--card)",
  border: "1px solid var(--border)",
  borderRadius: 10,
  fontSize: 12,
  color: "var(--foreground)",
  boxShadow: "none",
};
const cursor = { fill: "var(--muted)", opacity: 0.5 };
const HEIGHT = 240;

export const CATEGORY_ORDER = ["compute", "storage", "streaming", "other"];
const CATEGORY_LABEL: Record<string, string> = {
  compute: "Compute",
  storage: "Storage",
  streaming: "Streaming",
  other: "Other",
};

function categoryColor(cat: string): string {
  const i = CATEGORY_ORDER.indexOf(cat);
  return i >= 0 && i < 3 ? SERIES[i] : OTHER;
}

/** Daily cost stacked by cost category (compute / storage / streaming / other). */
export function CategoryBars({ rows, currency }: { rows: Row[]; currency: string | null }) {
  const cats = CATEGORY_ORDER.filter((c) => rows.some((r) => r.cost_category === c));
  const byDay = new Map<string, Record<string, number | string>>();
  for (const r of rows) {
    const d = String(r.day).slice(0, 10);
    const entry = byDay.get(d) ?? { day: d };
    entry[String(r.cost_category)] = num(entry[String(r.cost_category)]) + num(r.cost);
    byDay.set(d, entry);
  }
  const data = [...byDay.values()].sort((a, b) => String(a.day).localeCompare(String(b.day)));
  return (
    <>
      <ResponsiveContainer width="100%" height={HEIGHT}>
        <BarChart data={data} barCategoryGap={2}>
          <CartesianGrid {...grid} />
          <XAxis dataKey="day" tickFormatter={day} tick={axis} tickLine={false} axisLine={false} minTickGap={24} />
          <YAxis tickFormatter={(v) => compactMoney(v, currency)} tick={axis} tickLine={false} axisLine={false} width={56} />
          <Tooltip
            cursor={cursor}
            contentStyle={tooltipStyle}
            labelFormatter={(v) => day(v)}
            formatter={(v, name) => [money(v, currency), CATEGORY_LABEL[String(name)] ?? String(name)]}
          />
          {cats.map((c, i) => (
            <Bar
              key={c}
              dataKey={c}
              stackId="cost"
              fill={categoryColor(c)}
              stroke="var(--card)"
              strokeWidth={1}
              radius={i === cats.length - 1 ? [4, 4, 0, 0] : 0}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
      {cats.length > 1 && <Legend items={cats.map((c) => ({ label: CATEGORY_LABEL[c] ?? c, color: categoryColor(c) }))} />}
    </>
  );
}

/** One measure per day as bars. */
export function DailyBars({
  rows,
  valueKey,
  format,
  axisFormat,
  label,
}: {
  rows: Row[];
  valueKey: string;
  format: (v: unknown) => string;
  axisFormat: (v: unknown) => string;
  label: string;
}) {
  const data = rows.map((r) => ({ day: String(r.day).slice(0, 10), value: num(r[valueKey]) }));
  return (
    <ResponsiveContainer width="100%" height={HEIGHT}>
      <BarChart data={data} barCategoryGap={2}>
        <CartesianGrid {...grid} />
        <XAxis dataKey="day" tickFormatter={day} tick={axis} tickLine={false} axisLine={false} minTickGap={24} />
        <YAxis tickFormatter={axisFormat} tick={axis} tickLine={false} axisLine={false} width={56} />
        <Tooltip
          cursor={cursor}
          contentStyle={tooltipStyle}
          labelFormatter={(v) => day(v)}
          formatter={(v) => [format(v), label]}
        />
        <Bar dataKey="value" fill={SERIES[0]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Daily cost against its 7-day and 30-day rolling averages. */
export function TrendLines({ rows, currency }: { rows: Row[]; currency: string | null }) {
  const lines = [
    { key: "daily_cost", label: "Daily", color: SERIES[0], width: 2 },
    { key: "rolling_7d_avg_cost", label: "7-day average", color: SERIES[1], width: 2 },
    { key: "rolling_30d_avg_cost", label: "30-day average", color: SERIES[2], width: 2 },
  ];
  const data = rows.map((r) => ({ ...r, day: String(r.day).slice(0, 10) }));
  return (
    <>
      <ResponsiveContainer width="100%" height={HEIGHT}>
        <LineChart data={data}>
          <CartesianGrid {...grid} />
          <XAxis dataKey="day" tickFormatter={day} tick={axis} tickLine={false} axisLine={false} minTickGap={24} />
          <YAxis tickFormatter={(v) => compactMoney(v, currency)} tick={axis} tickLine={false} axisLine={false} width={56} />
          <Tooltip
            contentStyle={tooltipStyle}
            labelFormatter={(v) => day(v)}
            formatter={(v, name) => [money(v, currency), lines.find((l) => l.key === name)?.label ?? String(name)]}
          />
          {lines.map((l) => (
            <Line
              key={l.key}
              dataKey={l.key}
              stroke={l.color}
              strokeWidth={l.width}
              dot={false}
              activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--card)" }}
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
      <Legend items={lines.map((l) => ({ label: l.label, color: l.color }))} />
    </>
  );
}

/** Weekly spend bars with the median weekly limit as a reference line. */
export function WeeklyBars({ rows, currency }: { rows: Row[]; currency: string | null }) {
  const data = [...rows]
    .sort((a, b) => String(a.week_start).localeCompare(String(b.week_start)))
    .map((r) => ({
      week: String(r.week_start).slice(0, 10),
      cost: num(r.is_complete_week ? r.total_cost : r.full_week_pace),
      current: Boolean(r.is_current_week),
    }));
  const limit = rows.length ? num(rows[0].weekly_limit) : 0;
  return (
    <>
      <ResponsiveContainer width="100%" height={HEIGHT}>
        <BarChart data={data} barCategoryGap={4}>
          <CartesianGrid {...grid} />
          <XAxis dataKey="week" tickFormatter={day} tick={axis} tickLine={false} axisLine={false} minTickGap={16} />
          <YAxis tickFormatter={(v) => compactMoney(v, currency)} tick={axis} tickLine={false} axisLine={false} width={56} />
          <Tooltip
            cursor={cursor}
            contentStyle={tooltipStyle}
            labelFormatter={(v) => `Week of ${day(v)}`}
            formatter={(v, _n, item) => [
              money(v, currency),
              (item?.payload as { current?: boolean })?.current ? "Pace (current week)" : "Spend",
            ]}
          />
          {limit > 0 && (
            <ReferenceLine
              y={limit}
              stroke="var(--finops-limit)"
              strokeDasharray="4 3"
              strokeWidth={1.5}
              label={{ value: `Limit ${money(limit, currency)}`, position: "insideTopRight", fill: "var(--muted-foreground)", fontSize: 11 }}
            />
          )}
          <Bar dataKey="cost" fill={SERIES[0]} radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
      <p className="mt-2 text-xs text-muted-foreground">
        Limit = median of all complete weeks. The current week shows its full-week pace.
      </p>
    </>
  );
}

/** Top N entities as horizontal bars. */
export function TopBars({
  rows,
  labelKey,
  valueKey,
  currency,
  top = 10,
}: {
  rows: Row[];
  labelKey: string;
  valueKey: string;
  currency: string | null;
  top?: number;
}) {
  const data = [...rows]
    .sort((a, b) => num(b[valueKey]) - num(a[valueKey]))
    .slice(0, top)
    .map((r) => ({ label: String(r[labelKey] ?? "—"), value: num(r[valueKey]) }));
  return (
    <ResponsiveContainer width="100%" height={Math.max(160, data.length * 28 + 24)}>
      <BarChart data={data} layout="vertical" barCategoryGap={4} margin={{ left: 8, right: 16 }}>
        <CartesianGrid stroke="var(--border)" horizontal={false} />
        <XAxis type="number" tickFormatter={(v) => compactMoney(v, currency)} tick={axis} tickLine={false} axisLine={false} />
        <YAxis
          type="category"
          dataKey="label"
          width={200}
          tick={axis}
          tickLine={false}
          axisLine={false}
          tickFormatter={(v: string) => (v.length > 32 ? `${v.slice(0, 31)}…` : v)}
        />
        <Tooltip cursor={cursor} contentStyle={tooltipStyle} formatter={(v) => [money(v, currency), "Cost"]} />
        <Bar dataKey="value" fill={SERIES[0]} radius={[0, 4, 4, 0]} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Daily cost stacked by the top 5 entities plus "Other". */
export function TopNStack({
  rows,
  entityKey,
  valueKey,
  currency,
}: {
  rows: Row[];
  entityKey: string;
  valueKey: string;
  currency: string | null;
}) {
  const totals = new Map<string, number>();
  for (const r of rows) totals.set(String(r[entityKey]), (totals.get(String(r[entityKey])) ?? 0) + num(r[valueKey]));
  const top = [...totals.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5)
    .map(([k]) => k)
    .sort();
  const hasOther = totals.size > top.length;
  const byDay = new Map<string, Record<string, number | string>>();
  for (const r of rows) {
    const d = String(r.day).slice(0, 10);
    const key = top.includes(String(r[entityKey])) ? String(r[entityKey]) : "Other";
    const entry = byDay.get(d) ?? { day: d };
    entry[key] = num(entry[key]) + num(r[valueKey]);
    byDay.set(d, entry);
  }
  const data = [...byDay.values()].sort((a, b) => String(a.day).localeCompare(String(b.day)));
  const keys = hasOther ? [...top, "Other"] : top;
  const color = (k: string) => (k === "Other" ? OTHER : SERIES[top.indexOf(k)]);
  return (
    <>
      <ResponsiveContainer width="100%" height={HEIGHT}>
        <BarChart data={data} barCategoryGap={2}>
          <CartesianGrid {...grid} />
          <XAxis dataKey="day" tickFormatter={day} tick={axis} tickLine={false} axisLine={false} minTickGap={24} />
          <YAxis tickFormatter={(v) => compactMoney(v, currency)} tick={axis} tickLine={false} axisLine={false} width={56} />
          <Tooltip cursor={cursor} contentStyle={tooltipStyle} labelFormatter={(v) => day(v)} formatter={(v, name) => [money(v, currency), String(name)]} />
          {keys.map((k, i) => (
            <Bar
              key={k}
              dataKey={k}
              stackId="s"
              fill={color(k)}
              stroke="var(--card)"
              strokeWidth={1}
              radius={i === keys.length - 1 ? [4, 4, 0, 0] : 0}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
      <Legend items={keys.map((k) => ({ label: k, color: color(k) }))} />
    </>
  );
}
