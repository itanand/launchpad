"use client";

import { useEffect, useMemo, useRef, useState } from "react";

/* Small SVG charts for monitoring history. No chart library: lines, a crosshair tooltip, threshold rules.
   Colours: categorical slots 1-2 for series; status amber/red only for warning/critical thresholds. */

export const SERIES = ["#2a78d6", "#eb6834"];
const INK = { muted: "#64748b", grid: "#e2e8f0", text: "#0f172a" };
const STATUS = { warning: "#d97706", critical: "#dc2626" };

export interface Series { name: string; values: (number | null)[] }
export interface Threshold { value: number; level: "warning" | "critical" }

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

function niceMax(v: number) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

function timeLabel(t: number, spanMs: number) {
  const d = new Date(t);
  return spanMs > 36 * 3600 * 1000
    ? d.toLocaleDateString(undefined, { month: "short", day: "numeric" })
    : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** Line chart over time. `times` are epoch ms, one per value in every series. Gaps break the line. */
export function LineChart({
  title,
  times,
  series,
  format,
  yMax,
  thresholds = [],
  height = 160,
}: {
  title: string;
  times: number[];
  series: Series[];
  format: (v: number) => string;
  yMax?: number;
  thresholds?: Threshold[];
  height?: number;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const pad = { l: 44, r: 12, t: 10, b: 22 };
  const iw = Math.max(0, width - pad.l - pad.r);
  const ih = height - pad.t - pad.b;

  const { t0, t1, max, gap } = useMemo(() => {
    const all = series.flatMap((s) => s.values.filter((v): v is number => v !== null));
    const top = yMax ?? niceMax(Math.max(...all, ...thresholds.map((t) => t.value), 0) * 1.1);
    const steps = times.slice(1).map((t, i) => t - times[i]).sort((a, b) => a - b);
    const median = steps.length ? steps[Math.floor(steps.length / 2)] : 0;
    return { t0: times[0] ?? 0, t1: times[times.length - 1] ?? 1, max: top, gap: median * 3 };
  }, [times, series, yMax, thresholds]);

  const x = (t: number) => pad.l + (t1 === t0 ? iw / 2 : ((t - t0) / (t1 - t0)) * iw);
  const y = (v: number) => pad.t + ih - (Math.min(v, max) / max) * ih;

  function path(values: (number | null)[]) {
    let d = "";
    let pen = false;
    values.forEach((v, i) => {
      if (v === null || (i > 0 && gap && times[i] - times[i - 1] > gap)) pen = false;
      if (v === null) return;
      d += `${pen ? "L" : "M"}${x(times[i]).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  }

  function onMove(e: React.PointerEvent<SVGRectElement>) {
    if (!times.length) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const t = t0 + ((e.clientX - rect.left) / Math.max(1, rect.width)) * (t1 - t0);
    let best = 0;
    for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - t) < Math.abs(times[best] - t)) best = i;
    setHover(best);
  }

  const ticks = [0, max / 2, max];
  const empty = !times.length || series.every((s) => s.values.every((v) => v === null));

  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 flex items-center justify-between gap-2 text-xs">
        <span className="font-medium text-slate-700">{title}</span>
        {series.length > 1 && (
          <span className="flex gap-3 text-slate-500">
            {series.map((s, i) => (
              <span key={s.name} className="inline-flex items-center gap-1.5">
                <span className="h-0.5 w-3 rounded" style={{ background: SERIES[i] }} /> {s.name}
              </span>
            ))}
          </span>
        )}
      </figcaption>
      <div ref={ref} className="relative" style={{ height }}>
        {empty ? (
          <div className="grid h-full place-items-center rounded-lg bg-slate-50 text-xs text-slate-400">No data in this range</div>
        ) : width > 0 && (
          <svg width={width} height={height} role="img" aria-label={title}>
            {ticks.map((v) => (
              <g key={v}>
                <line x1={pad.l} x2={pad.l + iw} y1={y(v)} y2={y(v)} stroke={INK.grid} strokeWidth={1} />
                <text x={pad.l - 6} y={y(v)} dy="0.32em" textAnchor="end" fontSize={10} fill={INK.muted}>{format(v)}</text>
              </g>
            ))}
            {[t0, (t0 + t1) / 2, t1].map((t, i) => (
              <text key={i} x={x(t)} y={height - 6} textAnchor={i === 0 ? "start" : i === 2 ? "end" : "middle"} fontSize={10} fill={INK.muted}>
                {timeLabel(t, t1 - t0)}
              </text>
            ))}
            {thresholds.filter((th) => th.value <= max).map((th) => (
              <g key={th.level}>
                <line x1={pad.l} x2={pad.l + iw} y1={y(th.value)} y2={y(th.value)} stroke={STATUS[th.level]} strokeWidth={1} strokeDasharray="4 3" />
                <text x={pad.l + iw} y={y(th.value) - 3} textAnchor="end" fontSize={10} fill={INK.muted}>{th.level} {format(th.value)}</text>
              </g>
            ))}
            {series.map((s, i) => (
              <path key={s.name} d={path(s.values)} fill="none" stroke={SERIES[i]} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
            ))}
            {hover !== null && (
              <g pointerEvents="none">
                <line x1={x(times[hover])} x2={x(times[hover])} y1={pad.t} y2={pad.t + ih} stroke={INK.muted} strokeWidth={1} />
                {series.map((s, i) => s.values[hover] !== null && (
                  <circle key={s.name} cx={x(times[hover])} cy={y(s.values[hover] as number)} r={4} fill={SERIES[i]} stroke="#fff" strokeWidth={2} />
                ))}
              </g>
            )}
            <rect x={pad.l} y={0} width={iw} height={height} fill="transparent" onPointerMove={onMove} onPointerLeave={() => setHover(null)} />
          </svg>
        )}
        {hover !== null && width > 0 && (
          <div
            className="pointer-events-none absolute top-0 z-10 rounded-lg bg-white px-2.5 py-1.5 text-xs shadow-lg ring-1 ring-slate-200"
            style={x(times[hover]) > width / 2 ? { right: width - x(times[hover]) + 8 } : { left: x(times[hover]) + 8 }}
          >
            <div className="text-slate-500">{new Date(times[hover]).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</div>
            {series.map((s, i) => (
              <div key={s.name} className="mt-0.5 flex items-center gap-2">
                <span className="h-0.5 w-3 rounded" style={{ background: SERIES[i] }} />
                <span className="font-semibold text-slate-900 tabular-nums">{s.values[hover] === null ? "—" : format(s.values[hover] as number)}</span>
                {series.length > 1 && <span className="text-slate-500">{s.name}</span>}
              </div>
            ))}
          </div>
        )}
      </div>
    </figure>
  );
}

/** Tiny 0-100% trend for table cells. Native tooltip carries the latest value. */
export function Sparkline({ values, label, width = 96, height = 24 }: { values: (number | null)[]; label: string; width?: number; height?: number }) {
  const last = [...values].reverse().find((v) => v !== null);
  if (last === undefined) return <span className="text-xs text-slate-400">—</span>;
  const step = values.length > 1 ? width / (values.length - 1) : 0;
  let d = "";
  let pen = false;
  values.forEach((v, i) => {
    if (v === null) { pen = false; return; }
    d += `${pen ? "L" : "M"}${(i * step).toFixed(1)},${(height - 2 - (Math.min(v, 100) / 100) * (height - 4)).toFixed(1)}`;
    pen = true;
  });
  return (
    <svg width={width} height={height} role="img" aria-label={`${label}, latest ${last.toFixed(0)}%`}>
      <title>{`${label}: latest ${last.toFixed(0)}% (6 h)`}</title>
      <line x1={0} x2={width} y1={height - 2} y2={height - 2} stroke={INK.grid} />
      <path d={d} fill="none" stroke={SERIES[0]} strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
}
