import { useMemo, useState } from "react";
import { EmptyState } from "@/components/ui/states";
import type { SingleReport } from "@/lib/single-opportunity";
import { formatCurrency } from "@/lib/utils";
import { useText } from "./opportunity-labels";

type Points = SingleReport["equity"];

function plot(points: Points, budget: number) {
  const values = points.map(p => p.value);
  const max = Math.max(budget, ...values);
  const min = Math.min(budget, ...values);
  const range = Math.max(1, max - min);
  const x = (i: number) => points.length > 1 ? 100 * i / (points.length - 1) : 50;
  const y = (value: number) => 50 + 90 * ((min + max) / 2 - value) / range;
  const line = points.map((p, i) => x(i).toFixed(3) + "," + y(p.value).toFixed(3)).join(" ");
  return { x, y, line, ticks: max > min ? [min, max] : [budget] };
}

/** Pointer previews stay local. Committing a session updates the linked ranking and URL. */
export function SingleEquityChart({ points, budget, day, choose }: {
  points: Points; budget: number; day: string; choose: (value: string) => void;
}) {
  const t = useText();
  const [preview, setPreview] = useState<number | null>(null);
  const { x, y, line, ticks } = useMemo(() => plot(points, budget), [points, budget]);
  if (!points.length) return <EmptyState title={t("暂无逐日总资产", "No daily equity records")} />;
  const current = points.findIndex(p => p.day === day);
  const index = preview ?? current;
  const mark = points[index];
  const last = points.length - 1;
  function at(element: HTMLElement, clientX: number) {
    const { left, width } = element.getBoundingClientRect();
    return Math.min(last, Math.max(0, Math.round((clientX - left) / Math.max(1, width) * last)));
  }
  function select(i: number) {
    setPreview(null);
    choose(points[Math.max(0, Math.min(last, i))].day);
  }
  const readout = mark ? mark.day + " · ¥" + formatCurrency(mark.value) : t("当日无记录", "No record on this date");
  return <figure className="min-w-0 space-y-3">
    <figcaption className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h3 className="font-semibold">{t("收盘总资产", "Closing equity")}</h3>
      <span className="text-sm">{readout}</span>
    </figcaption>
    <div className="relative ml-14 mr-1 h-36 sm:h-44 lg:h-72 xl:h-80">
      {ticks.map(value => <span key={value} style={{ top: y(value) + "%" }}
        className="absolute right-full mr-2 -translate-y-1/2 text-xs text-muted-foreground">{formatCurrency(value, 0)}</span>)}
      <div role="slider" tabIndex={0} aria-label={t("在资金曲线上选日期", "Select date on equity curve")}
        aria-valuemin={1} aria-valuemax={points.length} aria-valuenow={Math.max(0, index) + 1} aria-valuetext={readout}
        className="relative h-full touch-pan-y cursor-crosshair focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
        onPointerMove={e => { if (e.pointerType === "mouse") setPreview(at(e.currentTarget, e.clientX)); }}
        onPointerLeave={() => setPreview(null)}
        onClick={e => select(at(e.currentTarget, e.clientX))}
        onKeyDown={e => {
          if (e.key === "ArrowLeft" || e.key === "ArrowDown") select(index - 1);
          else if (e.key === "ArrowRight" || e.key === "ArrowUp") select(index + 1);
          else if (e.key === "Home") select(0);
          else if (e.key === "End") select(last);
          else if (e.key === "Enter" || e.key === " ") select(index);
          else return;
          e.preventDefault();
        }}>
        <svg aria-hidden className="block size-full overflow-visible" viewBox="0 0 100 100" preserveAspectRatio="none">
          {ticks.map(value => <line key={value} x2="100" y1={y(value)} y2={y(value)}
            stroke="hsl(var(--border))" vectorEffect="non-scaling-stroke" />)}
          <line x2="100" y1={y(budget)} y2={y(budget)} stroke="hsl(var(--muted-foreground))"
            strokeDasharray="4 4" vectorEffect="non-scaling-stroke" />
          <polyline points={line} fill="none" stroke="hsl(var(--chart-1))" vectorEffect="non-scaling-stroke"
            strokeLinejoin="round" strokeWidth={1.8} />
        </svg>
        {mark && <>
          <span aria-hidden className="absolute inset-y-0 border-l border-foreground/60" style={{ left: x(index) + "%" }} />
          <span aria-hidden className="absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-card bg-chart-1"
            style={{ left: x(index) + "%", top: y(mark.value) + "%" }} />
        </>}
      </div>
    </div>
    <div className="ml-14 flex justify-between text-xs text-muted-foreground">
      <span>{points[0].day}</span>{last > 0 && <span>{points[last].day}</span>}
    </div>
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
      <span><span aria-hidden className="mr-1 inline-block w-5 border-t border-dashed border-current align-middle" />
        {t("起始资金", "Starting cash")} ¥{formatCurrency(budget, 0)}</span>
      <span>{t("点选或用方向键按日复盘", "Click or use arrow keys to review a day")}</span>
    </div>
  </figure>;
}
