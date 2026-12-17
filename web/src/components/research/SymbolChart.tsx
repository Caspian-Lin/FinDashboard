import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import type { Bar } from "@/lib/symbol-review";

const UP = "hsl(var(--up))";
const DOWN = "hsl(var(--down))";
const MUTED = "hsl(var(--muted-foreground))";
const GRID = "hsl(var(--border))";
const DIF = "hsl(var(--chart-1))";
const DEA = "hsl(var(--chart-4))";

function number(value: number | null, scale = 2) {
  return value == null ? "—" : value.toLocaleString("en-US", { maximumFractionDigits: scale });
}

function geometry(bars: Bar[], width: number) {
  const low = Math.min(...bars.map((bar) => bar.low));
  const high = Math.max(...bars.map((bar) => bar.high));
  const maxVol = Math.max(1, ...bars.map((bar) => bar.volume ?? 0));
  const osc = Math.max(0.00001, ...bars.flatMap((bar) => [Math.abs(bar.macd), Math.abs(bar.dif), Math.abs(bar.dea)]));
  const step = (width - 4) / bars.length;
  const body = Math.min(18, Math.max(0.7, step * 0.7));
  const priceY = (price: number) => high === low ? 112 : 14 + ((high - price) / (high - low)) * 196;
  const macdY = (value: number) => 343 - (value / osc) * 40;
  const x = (i: number) => 2 + step * (i + 0.5);
  const line = (key: "dif" | "dea") => bars.map((b, i) => `${x(i)},${macdY(b[key])}`).join(" ");
  const ticks = high === low ? [high] : [high, (high + low) / 2, low];
  return {
    step, x, content: (
      <>
        {ticks.map((price) => (
          <g key={price}>
            <line x1={0} x2={width} y1={priceY(price)} y2={priceY(price)} stroke={GRID} strokeDasharray="3 3" />
            <text x={width + 6} y={priceY(price) + 4} fill={MUTED}>{number(price, 3)}</text>
          </g>
        ))}
        {[224, 292, 343, 393].map((y) => <line key={y} x1={0} x2={width} y1={y} y2={y} stroke={GRID} />)}
        <text x={width + 6} y={247} fill={MUTED}>VOL</text>
        <text x={width + 6} y={319} fill={MUTED}>MACD</text>
        <text x={width + 6} y={347} fill={MUTED}>0</text>
        {bars.map((bar, i) => {
          const color = bar.close >= bar.open ? UP : DOWN;
          const top = priceY(Math.max(bar.open, bar.close));
          const height = Math.max(1, Math.abs(priceY(bar.open) - priceY(bar.close)));
          const vol = ((bar.volume ?? 0) / maxVol) * 57;
          return (
            <g key={bar.date} transform={`translate(${x(i)},0)`}>
              <line y1={priceY(bar.high)} y2={priceY(bar.low)} stroke={color} />
              <rect x={-body / 2} y={top} width={body} height={height} fill={color} />
              <rect x={-body / 2} y={292 - vol} width={body} height={vol} fill={color} opacity={0.78} />
              <rect x={-body / 2} y={Math.min(343, macdY(bar.macd))} width={body}
                height={Math.abs(343 - macdY(bar.macd))} fill={bar.macd >= 0 ? UP : DOWN} />
            </g>
          );
        })}
        <polyline points={line("dif")} stroke={DIF} fill="none" strokeWidth={1.6} />
        <polyline points={line("dea")} stroke={DEA} fill="none" strokeWidth={1.6} />
        <text x={0} y={412} fill={MUTED}>{bars[0].date}</text>
        {width > 350 && bars.length > 2 && (
          <text x={width / 2} y={412} textAnchor="middle" fill={MUTED}>{bars[Math.floor(bars.length / 2)].date}</text>
        )}
        {bars.length > 1 && <text x={width} y={412} textAnchor="end" fill={MUTED}>{bars.at(-1)?.date}</text>}
      </>
    ),
  };
}

/** 单一时间轴。移动只读本地数据，明确选日后才重新加载该时点可见的指标。 */
export function SymbolChart({ bars, onSelect, volumeUnit }: {
  bars: Bar[];
  onSelect?: (day: string) => void;
  volumeUnit: string;
}) {
  const { tl } = useT();
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(680);
  const [cursor, setCursor] = useState(bars.length - 1);
  const index = Math.max(0, Math.min(cursor, bars.length - 1));
  const b = bars[index];
  useEffect(() => {
    const element = container.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(130, Math.floor(entry.contentRect.width) - 68)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const plot = useMemo(() => geometry(bars, width), [bars, width]);
  const atX = (clientX: number) => {
    const left = container.current?.getBoundingClientRect().left ?? 0;
    setCursor(Math.max(0, Math.min(bars.length - 1, Math.floor((clientX - left - 2) / plot.step))));
  };
  const stats = [
    [tl({ zh: "开", en: "O" }), b.open], [tl({ zh: "高", en: "H" }), b.high],
    [tl({ zh: "低", en: "L" }), b.low], [tl({ zh: "收", en: "C" }), b.close],
  ] as const;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums">
        <span className="font-medium">{b.date}</span>
        {stats.map(([label, value]) => <span key={label}>{label} {number(value, 3)}</span>)}
        <span>{tl({ zh: "成交量", en: "Volume" })} {number(b.volume, 0)} {volumeUnit}</span>
        <span>{tl({ zh: "成交额", en: "Amount" })} {number(b.amount)}</span>
      </div>
      <div className="flex flex-wrap gap-x-3 text-xs tabular-nums">
        <span><span aria-hidden className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: DIF }} />DIF {number(b.dif, 4)}</span>
        <span><span aria-hidden className="mr-1 inline-block h-0.5 w-3 align-middle" style={{ background: DEA }} />DEA {number(b.dea, 4)}</span>
        <span>MACD {number(b.macd, 4)}</span>
      </div>
      <div ref={container} role="slider" tabIndex={0}
        className="w-full touch-pan-y rounded focus-visible:outline focus-visible:outline-ring"
        aria-label={tl({ zh: "日线、成交量和 MACD 选日", en: "Select a day on the price, volume and MACD chart" })}
        aria-valuemin={1} aria-valuemax={bars.length} aria-valuenow={index + 1}
        aria-valuetext={`${b.date} · ${b.close}`}
        onPointerMove={(event) => atX(event.clientX)}
        onPointerDown={(event) => atX(event.clientX)}
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft" || event.key === "ArrowDown") setCursor(Math.max(0, index - 1));
          else if (event.key === "ArrowRight" || event.key === "ArrowUp") setCursor(Math.min(bars.length - 1, index + 1));
          else if (event.key === "Home") setCursor(0);
          else if (event.key === "End") setCursor(bars.length - 1);
          else if (event.key === "Enter" && onSelect) onSelect(b.date);
          else return;
          event.preventDefault();
        }}>
        <svg viewBox={`0 0 ${width + 68} 420`} aria-hidden="true" className="block w-full cursor-crosshair select-none font-mono text-[11px]">
          {plot.content}
          <line x1={plot.x(index)} x2={plot.x(index)} y1={5} y2={393} stroke={MUTED} strokeDasharray="4 3" />
        </svg>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="icon" disabled={!index} onClick={() => setCursor(index - 1)}
          aria-label={tl({ zh: "上一交易日", en: "Previous trading day" })}><ChevronLeft className="size-4" /></Button>
        <span className="text-sm tabular-nums">{b.date}</span>
        <Button variant="outline" size="icon" disabled={index === bars.length - 1} onClick={() => setCursor(index + 1)}
          aria-label={tl({ zh: "下一交易日", en: "Next trading day" })}><ChevronRight className="size-4" /></Button>
        {onSelect && <Button size="sm" variant="secondary" onClick={() => onSelect(b.date)}>
          {tl({ zh: "按这天查看估值和财报", en: "Use this date for financials" })}
        </Button>}
      </div>
    </div>
  );
}
