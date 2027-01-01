/**
 * 共享报告套件(从 pages/research/Reports.tsx 抽出):
 * 类型 / 指标工具 / 权益与回撤图表 / 指标与成交摘要渲染件 / ReportContent,
 * 以及按 runId 自取数据的 RunReportView(Reports 聚合页与研究运行详情页签共用)。
 */
import { type ReactNode, useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import {
  ArrowLeft,
  BarChart3,
  Download,
  FileText,
  Gauge,
  Layers,
  LineChart as LineChartIcon,
  Target,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  usePlotArea,
  useXAxisInverseDataSnapScale,
  XAxis,
  YAxis,
  ZIndexLayer,
} from "recharts";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { StatusBadge } from "@/components/ui/status-badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { StatCard } from "@/components/ui/stat-card";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import {
  researchRunApi,
  type ResearchRunSummary,
} from "@/lib/research";
import {
  cn,
  formatCurrency,
  formatNumber,
  formatPercent,
  timeAgo,
} from "@/lib/utils";
import { useT, type LocalizedText } from "@/i18n";
import { interpretReturn } from "@/lib/research-conclusions";
import { runSchedule } from "@/lib/research-semantics";
import { RunDayReview, type ReviewNavigation } from "./RunDayReview";
import { RunPeriodComparison } from "./PeriodComparison";

export interface EquityPoint {
  timestamp: string;
  equity: number;
}

export interface ReportMetrics {
  total_return: number | null;
  annual_return: number | null;
  sharpe_ratio: number | null;
  max_drawdown: number | null;
  win_rate: number | null;
  total_trades: number | null;
}

export interface ExtraMetric {
  label: string;
  value: number;
  format: "percent" | "number";
}

const EXTRA_METRIC_DEFS: {
  key: string;
  label: LocalizedText;
  format: "percent" | "number";
}[] = [
  { key: "profit_factor", label: { zh: "盈亏比", en: "Profit factor" }, format: "number" },
  { key: "sortino_ratio", label: { zh: "Sortino", en: "Sortino" }, format: "number" },
  { key: "calmar_ratio", label: { zh: "Calmar", en: "Calmar" }, format: "number" },
  { key: "volatility", label: { zh: "年化波动率", en: "Annualized volatility" }, format: "percent" },
  { key: "avg_win", label: { zh: "平均盈利", en: "Average win" }, format: "percent" },
  { key: "avg_loss", label: { zh: "平均亏损", en: "Average loss" }, format: "percent" },
  { key: "max_runup", label: { zh: "最大涨幅", en: "Max runup" }, format: "percent" },
  { key: "longest_win_streak", label: { zh: "最长连胜", en: "Longest win streak" }, format: "number" },
  { key: "longest_loss_streak", label: { zh: "最长连亏", en: "Longest loss streak" }, format: "number" },
];

export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error ? err.message : fallback;
}

export function pnlColor(v: number | null | undefined): string {
  if (v === null || v === undefined) return "text-muted-foreground";
  if (v > 0) return "text-success";
  if (v < 0) return "text-destructive";
  return "text-muted-foreground";
}

export function runVersion(run: ResearchRunSummary): number | null {
  if (typeof run.strategy_version === "number") return run.strategy_version;
  const frozenVersion = run.manifest?.strategy_version;
  if (typeof frozenVersion === "number") return frozenVersion;
  const legacyVersion = run.manifest?.strategy_spec_version;
  return typeof legacyVersion === "number" ? legacyVersion : null;
}

export function runCapital(run: ResearchRunSummary): number | null {
  if (typeof run.initial_capital === "number") return run.initial_capital;
  const value = Number(run.initial_capital ?? run.manifest?.initial_capital);
  return Number.isFinite(value) ? value : null;
}

export function shortDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function fullDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

function monthYearDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit" });
}

const DAY_MS = 24 * 3600 * 1000;

/**
 * 序列跨度超过一年时,横轴刻度必须带年份:纯「月/日」刻度会把 11 年的
 * 2015/03 → 2026/09 读成「03/10 → 09/04」的倒序半年区间(用户走查实测误读)。
 */
export function spansOverAYear(timestamps: string[]): boolean {
  if (timestamps.length < 2) return false;
  const first = new Date(timestamps[0]).getTime();
  const last = new Date(timestamps[timestamps.length - 1]).getTime();
  if (!Number.isFinite(first) || !Number.isFinite(last)) return false;
  return last - first > 366 * DAY_MS;
}

export function getMetric(
  result: Record<string, unknown> | undefined,
  key: string | string[],
  defaultVal?: number,
): number;
export function getMetric(
  result: Record<string, unknown> | undefined,
  key: string | string[],
  defaultVal: null,
): number | null;
export function getMetric(
  result: Record<string, unknown> | undefined,
  key: string | string[],
  defaultVal: number | null = 0,
): number | null {
  if (!result) return defaultVal;
  // 研究运行 result 的字段名与报告指标不同源:总收益/年化/成交笔数
  // 在后端叫 strategy_return / annualized_return / fill_count,按序取别名。
  const keys = typeof key === "string" ? [key] : key;
  for (const k of keys) {
    const direct = result[k];
    if (typeof direct === "number" && Number.isFinite(direct)) return direct;
    const metrics = result["metrics"];
    if (metrics && typeof metrics === "object") {
      const nested = (metrics as Record<string, unknown>)[k];
      if (typeof nested === "number" && Number.isFinite(nested)) return nested;
    }
  }
  return defaultVal;
}

export function hasMetric(
  result: Record<string, unknown> | undefined,
  key: string,
): boolean {
  if (!result) return false;
  if (typeof result[key] === "number") return true;
  const metrics = result["metrics"];
  if (metrics && typeof metrics === "object") {
    return typeof (metrics as Record<string, unknown>)[key] === "number";
  }
  return false;
}

export function getEquityCurve(
  result: Record<string, unknown> | undefined,
): EquityPoint[] {
  if (!result) return [];
  const candidate =
    result["equity_curve"] ?? result["equity"] ?? result["curve"];
  if (!Array.isArray(candidate)) return [];
  const out: EquityPoint[] = [];
  for (const p of candidate) {
    if (!p || typeof p !== "object") continue;
    const rec = p as Record<string, unknown>;
    // 研究运行报告的权益点序列化为 {trade_date, equity:"<Decimal 字符串>"}
    // (contracts.EquityPoint asdict + Decimal→str),与回测/模拟的
    // {timestamp, equity:number} 形态并存,两种都接受。
    const timestamp = rec["timestamp"] ?? rec["trade_date"];
    const rawEquity = rec["equity"];
    const equity =
      typeof rawEquity === "number"
        ? rawEquity
        : typeof rawEquity === "string"
          ? Number(rawEquity)
          : NaN;
    if (typeof timestamp === "string" && Number.isFinite(equity)) {
      out.push({ timestamp, equity });
    }
  }
  return out;
}

export function computeDrawdownSeries(curve: EquityPoint[]): {
  series: { timestamp: string; drawdown: number }[];
  maxDrawdown: number;
} {
  const series: { timestamp: string; drawdown: number }[] = [];
  let peak = -Infinity;
  let maxDrawdown = 0;
  for (const pt of curve) {
    if (pt.equity > peak) peak = pt.equity;
    const dd = peak > 0 ? (peak - pt.equity) / peak : 0;
    if (dd > maxDrawdown) maxDrawdown = dd;
    series.push({ timestamp: pt.timestamp, drawdown: -dd });
  }
  return { series, maxDrawdown };
}

interface ChartTooltipProps {
  active?: boolean;
  payload?: { name?: string | number; value?: number | string; color?: string }[];
  label?: string | number;
}

function EquityTooltip({ active, payload, label }: ChartTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="rounded-md border border-border bg-popover px-3 py-2 text-xs">
      <p className="text-muted-foreground">
        {typeof label === "string" ? fullDate(label) : label}
      </p>
      {payload.map((p, i) => {
        const raw = p.value;
        const num = typeof raw === "number" ? raw : Number(raw);
        return (
          <p
            key={i}
            className="font-mono tabular-nums text-foreground"
            style={p.color ? { color: p.color } : undefined}
          >
            {p.name}: {Number.isFinite(num) ? formatCurrency(num) : "—"}
          </p>
        );
      })}
    </div>
  );
}

function DrawdownTooltip({ active, payload, label }: ChartTooltipProps) {
  const { tl } = useT();
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="rounded-md border border-border bg-popover px-3 py-2 text-xs">
      <p className="text-muted-foreground">
        {typeof label === "string" ? fullDate(label) : label}
      </p>
      {payload.map((p, i) => {
        const raw = p.value;
        const num = typeof raw === "number" ? raw : Number(raw);
        return (
          <p
            key={i}
            className="font-mono tabular-nums text-destructive"
          >
            {tl({ zh: "回撤", en: "Drawdown" })}: {Number.isFinite(num) ? formatPercent(num) : "—"}
          </p>
        );
      })}
    </div>
  );
}

// 触屏和快速单击时，上一帧 tooltip 的日期可能还未更新。直接按本次点击坐标选择数据点。
function DatePickerLayer({ review }: { review: ReviewNavigation }) {
  const plot = usePlotArea();
  const invert = useXAxisInverseDataSnapScale();
  if (!plot || !invert) return null;
  // 触屏可能把边缘轻触吸附到坐标轴刻度。覆盖刻度线，日期仍限制在绘图区内。
  const padding = 8;
  const width = plot.width + 2 * padding;
  return (
    <ZIndexLayer zIndex={2000}>
      <rect {...plot} x={plot.x - padding} width={width} fill="transparent" className="cursor-pointer"
        onClick={(event) => {
          const bounds = event.currentTarget.getBoundingClientRect();
          const x = (event.clientX - bounds.left) * width / bounds.width - padding;
          const label = invert(plot.x + Math.max(0, Math.min(plot.width, x)));
          if (typeof label === "string") review.pickDay(label.slice(0, 10));
        }}
      />
    </ZIndexLayer>
  );
}

export function EquityChart({ data, review }: { data: EquityPoint[]; review?: ReviewNavigation }) {
  const { tl } = useT();
  const tickFormatter = useMemo(
    () => (spansOverAYear(data.map((p) => p.timestamp)) ? monthYearDate : shortDate),
    [data],
  );
  if (data.length === 0) {
    return (
      <EmptyState
        icon={<LineChartIcon className="h-8 w-8" />}
        title={tl({ zh: "暂无权益数据", en: "No equity data" })}
        description={tl({ zh: "该运行尚未生成权益曲线。", en: "This run has not generated an equity curve yet." })}
      />
    );
  }
  return (
    <div className="h-[300px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart
          data={data}
          margin={{ top: 8, right: 16, bottom: 4, left: 8 }}
        >
          <CartesianGrid
            stroke="hsl(var(--border))"
            strokeDasharray="3 3"
            vertical={false}
          />
          <XAxis
            dataKey="timestamp"
            tickFormatter={tickFormatter}
            stroke="hsl(var(--border))"
            tick={{ fill: "hsl(var(--muted-foreground))", fontSize: 11 }}
            minTickGap={24}
          />
          <YAxis
            stroke="hsl(var(--border))"
            tick={{ fill: "hsl(var(--muted-foreground))", fontSize: 11 }}
            tickFormatter={(v: number) => formatCurrency(v, 0)}
            width={88}
            domain={["auto", "auto"]}
          />
          <Tooltip content={<EquityTooltip />} />
          {review?.date && <ReferenceLine x={review.date} stroke="hsl(var(--primary))" strokeDasharray="4 3" />}
          <Line
            type="monotone"
            dataKey="equity"
            name={tl({ zh: "权益", en: "Equity" })}
            stroke="hsl(var(--primary))"
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 3 }}
            isAnimationActive={false}
          />
          {review && <DatePickerLayer review={review} />}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

export function DrawdownChart({
  data,
  review,
}: {
  data: { timestamp: string; drawdown: number }[];
  review?: ReviewNavigation;
}) {
  const { tl } = useT();
  const tickFormatter = useMemo(
    () => (spansOverAYear(data.map((p) => p.timestamp)) ? monthYearDate : shortDate),
    [data],
  );
  if (data.length === 0) {
    return (
      <EmptyState
        icon={<TrendingDown className="h-8 w-8" />}
        title={tl({ zh: "暂无回撤数据", en: "No drawdown data" })}
        description={tl({ zh: "权益点数不足，无法计算回撤序列。", en: "Not enough equity points to compute the drawdown series." })}
      />
    );
  }
  return (
    <div className="h-[220px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart
          data={data}
          margin={{ top: 8, right: 16, bottom: 4, left: 8 }}
        >
          <defs>
            <linearGradient id="drawdownFill" x1="0" y1="0" x2="0" y2="1">
              <stop
                offset="0%"
                stopColor="hsl(var(--destructive))"
                stopOpacity={0.05}
              />
              <stop
                offset="100%"
                stopColor="hsl(var(--destructive))"
                stopOpacity={0.35}
              />
            </linearGradient>
          </defs>
          <CartesianGrid
            stroke="hsl(var(--border))"
            strokeDasharray="3 3"
            vertical={false}
          />
          <XAxis
            dataKey="timestamp"
            tickFormatter={tickFormatter}
            stroke="hsl(var(--border))"
            tick={{ fill: "hsl(var(--muted-foreground))", fontSize: 11 }}
            minTickGap={24}
          />
          <YAxis
            stroke="hsl(var(--border))"
            tick={{ fill: "hsl(var(--muted-foreground))", fontSize: 11 }}
            tickFormatter={(v: number) => formatPercent(v, 1)}
            width={72}
            domain={["auto", 0]}
          />
          <Tooltip content={<DrawdownTooltip />} />
          {review?.date && <ReferenceLine x={review.date} stroke="hsl(var(--primary))" strokeDasharray="4 3" />}
          <Area
            type="monotone"
            dataKey="drawdown"
            name={tl({ zh: "回撤", en: "Drawdown" })}
            stroke="hsl(var(--destructive))"
            strokeWidth={1.5}
            fill="url(#drawdownFill)"
            isAnimationActive={false}
          />
          {review && <DatePickerLayer review={review} />}
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

export function MetricsGrid({ metrics }: { metrics: ReportMetrics }) {
  const { tl } = useT();
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
      <StatCard
        label={tl({ zh: "总收益", en: "Total return" })}
        icon={TrendingUp}
        value={
          <span className={cn("font-mono tabular-nums", pnlColor(metrics.total_return))}>
            {formatPercent(metrics.total_return)}
          </span>
        }
      />
      <StatCard
        label={tl({ zh: "年化收益", en: "Annual return" })}
        icon={TrendingUp}
        value={
          <span className={cn("font-mono tabular-nums", pnlColor(metrics.annual_return))}>
            {formatPercent(metrics.annual_return)}
          </span>
        }
      />
      <StatCard
        label={tl({ zh: "夏普比率", en: "Sharpe ratio" })}
        icon={Gauge}
        value={
          <span className={cn("font-mono tabular-nums", pnlColor(metrics.sharpe_ratio))}>
            {formatNumber(metrics.sharpe_ratio, 3)}
          </span>
        }
      />
      <StatCard
        label={tl({ zh: "最大回撤", en: "Max drawdown" })}
        icon={TrendingDown}
        value={
          <span className="font-mono tabular-nums text-destructive">
            {formatPercent(metrics.max_drawdown === null ? null : -metrics.max_drawdown)}
          </span>
        }
        hint={metrics.max_drawdown !== null && metrics.max_drawdown > 0 ? tl({ zh: "峰值至谷值", en: "Peak to trough" }) : undefined}
      />
      <StatCard
        label={tl({ zh: "胜率", en: "Win rate" })}
        icon={Target}
        value={
          <span className="font-mono tabular-nums">
            {formatPercent(metrics.win_rate)}
          </span>
        }
      />
      <StatCard
        label={tl({ zh: "总成交笔数", en: "Total trades" })}
        icon={BarChart3}
        value={
          <span className="font-mono tabular-nums">
            {formatNumber(metrics.total_trades, 0)}
          </span>
        }
      />
    </div>
  );
}

export function TradeSummary({ extras }: { extras: ExtraMetric[] }) {
  const { tl } = useT();
  if (extras.length === 0) {
    return (
      <EmptyState
        icon={<Layers className="h-8 w-8" />}
        title={tl({ zh: "无额外交易明细", en: "No extra trade metrics" })}
        description={tl({ zh: "该运行结果未提供更多交易统计指标。", en: "This run result provides no additional trade statistics." })}
      />
    );
  }
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-4">
      {extras.map((e) => (
        <div
          key={e.label}
          className="rounded-lg border border-border bg-card p-3"
        >
          <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
            {e.label}
          </p>
          <p
            className={cn(
              "mt-1 font-mono text-base tabular-nums",
              e.format === "percent" && e.value !== 0
                ? pnlColor(e.value)
                : "text-foreground",
            )}
          >
            {e.format === "percent"
              ? formatPercent(e.value)
              : formatNumber(e.value, 3)}
          </p>
        </div>
      ))}
    </div>
  );
}

export interface ReportContentProps {
  metrics: ReportMetrics;
  equityCurve: EquityPoint[];
  extras: ExtraMetric[];
  sourceHref: string;
  sourceLabel: string;
  sourceId: string;
  meta?: ReactNode;
  summary?: ReactNode;
  lead?: ReactNode;
  embedded?: boolean;
  review?: ReviewNavigation;
  extra?: ReactNode;
  /** 报告导出下载基础路径(#157;仅 run/backtest 报告提供,模拟盘无导出)。 */
  exportBasePath?: string;
}

export function ReportContent({
  metrics,
  equityCurve,
  extras,
  sourceHref,
  sourceLabel,
  sourceId,
  meta,
  lead,
  embedded,
  summary,
  review,
  extra,
  exportBasePath,
}: ReportContentProps) {
  const { tl } = useT();
  const { series, maxDrawdown } = useMemo(
    () => computeDrawdownSeries(equityCurve),
    [equityCurve],
  );
  const realizedMaxDrawdown =
    maxDrawdown > 0 ? maxDrawdown : metrics.max_drawdown;
  const worstDay = maxDrawdown > 0
    ? series.find((p) => p.drawdown === -maxDrawdown)?.timestamp.slice(0, 10)
    : undefined;
  // 运行区间:权益曲线首末点即策略起止交易日,直接可见省得从刻度反推。
  const curveInterval = useMemo(() => {
    if (equityCurve.length < 2) return null;
    return {
      range: `${fullDate(equityCurve[0].timestamp)} ~ ${fullDate(
        equityCurve[equityCurve.length - 1].timestamp,
      )}`,
      points: formatNumber(equityCurve.length, 0),
    };
  }, [equityCurve]);

  return (
    <div className="space-y-4">
      {lead}
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 space-y-1.5">
              {!embedded && <CardTitle className="flex items-center gap-2 text-base">
                <FileText className="h-4 w-4 text-primary" />
                <span className="break-all font-mono text-sm">{sourceId}</span>
              </CardTitle>}
              {meta}
            </div>
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              {exportBasePath && (
                <>
                  <Button asChild variant="outline" size="sm">
                    <a
                      href={`${exportBasePath}?format=csv`}
                      download
                      title={tl({ zh: "导出 CSV(元信息 + 指标 + 权益曲线 + 成交,Excel 兼容)", en: "Export CSV (metadata + metrics + equity curve + trades, Excel compatible)" })}
                    >
                      <Download className="h-4 w-4" />
                      CSV
                    </a>
                  </Button>
                  <Button asChild variant="outline" size="sm">
                    <a
                      href={`${exportBasePath}?format=markdown`}
                      download
                      title={tl({ zh: "导出 Markdown 报告", en: "Export Markdown report" })}
                    >
                      <Download className="h-4 w-4" />
                      Markdown
                    </a>
                  </Button>
                </>
              )}
              <Button asChild variant="outline" size="sm">
                <Link to={sourceHref}>
                  <ArrowLeft className="h-4 w-4" />
                  {tl({ zh: "查看原始", en: "View " })}{sourceLabel}
                </Link>
              </Button>
            </div>
          </div>
        </CardHeader>
      </Card>

      {summary}
      <div>
        <h3 className="mb-2 text-sm font-semibold text-foreground">
          {tl({ zh: "绩效指标", en: "Performance metrics" })}
        </h3>
        <MetricsGrid metrics={metrics} />
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-base">{tl({ zh: "权益曲线", en: "Equity curve" })}</CardTitle>
            {curveInterval && (
              <p className="text-xs tabular-nums text-muted-foreground">
                {curveInterval.range}
                {" · "}
                {tl({
                  zh: `${curveInterval.points} 交易日`,
                  en: `${curveInterval.points} trading days`,
                })}
              </p>
            )}
          </div>
        </CardHeader>
        <CardContent>
          {review && equityCurve.length > 0 && (
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              {tl({ zh: "点击权益或回撤曲线上的日期，查看当日账本和最近一次决策。", en: "Click a point on either chart to review the ledger and latest decision." })}
              <Button size="sm" variant="outline" onClick={() => document.getElementById("run-day")?.scrollIntoView()}>
                {tl({ zh: "跳到按日复盘", en: "Go to daily review" })}
              </Button>
            </div>
          )}
          <EquityChart data={equityCurve} review={review} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between">
            <CardTitle className="text-base">{tl({ zh: "回撤分析", en: "Drawdown analysis" })}</CardTitle>
            <div className="text-right">
              <p className="text-xs text-muted-foreground">{tl({ zh: "最大回撤", en: "Max drawdown" })}</p>
              <p className="font-mono text-sm tabular-nums text-destructive">
                {formatPercent(realizedMaxDrawdown === null ? null : -realizedMaxDrawdown)}
              </p>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <DrawdownChart data={series} review={review} />
        </CardContent>
      </Card>

      {review && <RunDayReview {...review} worstDay={worstDay} />}
      <div>
        <h3 className="mb-2 text-sm font-semibold text-foreground">
          {tl({ zh: "交易明细摘要", en: "Trade summary" })}
        </h3>
        <TradeSummary extras={extras} />
      </div>

      {extra && (
        <>
          <Separator />
          <div>
            <h3 className="mb-2 text-sm font-semibold text-foreground">
              {tl({ zh: "持仓快照", en: "Position snapshot" })}
            </h3>
            {extra}
          </div>
        </>
      )}
    </div>
  );
}

function field(record: unknown, key: string): unknown {
  return record && typeof record === "object" && !Array.isArray(record)
    ? (record as Record<string, unknown>)[key]
    : undefined;
}

function amount(value: unknown): string {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return "—";
  const numeric = Number(value);
  return Number.isFinite(numeric) ? formatCurrency(numeric) : "—";
}

interface RunResultSummaryProps {
  next?: ReactNode;
  detail: Pick<ResearchRunSummary, "status" | "manifest" | "result" | "error_summary"> & {
    error_code?: string | null;
  };
}

export function RunResultSummary({ detail, next }: RunResultSummaryProps) {
  const { tl, lang } = useT();
  const result = detail.result ?? undefined;
  const schedule = runSchedule(detail, lang);
  const frequency: Record<string, LocalizedText> = {
    daily: { zh: "每个交易日", en: "Daily" },
    weekly: { zh: "每周", en: "Weekly" },
    monthly: { zh: "每月", en: "Monthly" },
    quarterly: { zh: "每季度", en: "Quarterly" },
    custom: { zh: "指定日期", en: "Custom dates" },
  };
  const timing = field(field(detail.manifest?.strategy_spec, "execution_model"), "timing");
  const points = Array.isArray(result?.equity_curve) ? result.equity_curve.length : 0;
  const cadence = schedule.mode === "single_shot"
    ? tl({ zh: "单快照", en: "Single snapshot" })
    : frequency[schedule.frequency] ? tl(frequency[schedule.frequency]) : schedule.frequency;
  const benchmark = result?.benchmark_symbol ?? field(detail.manifest?.benchmark_config, "symbol");
  const benchmarkReturn = getMetric(result, "benchmark_return", null);
  const excessReturn = getMetric(result, "excess_return", null);
  const returnValue = getMetric(result, ["strategy_return", "total_return"], null);
  const interpretation = interpretReturn(returnValue, benchmarkReturn, excessReturn, lang);
  const drawdown = getMetric(result, "max_drawdown", null);
  const releases = detail.manifest?.dataset_releases;
  const sample = Array.isArray(releases) && releases.some((item) => item?.artifact_id === "synthetic-starter-v1");
  const window = field(detail.manifest?.parameters, "research_window");
  const specPlan = field(detail.manifest?.strategy_spec, "validation_plan");
  const start = field(window, "decision_start") ?? field(specPlan, "test_start");
  const end = field(window, "decision_end") ?? field(specPlan, "test_end");
  const feePolicy = field(detail.manifest?.parameters, "fee_policy_version");
  const hasFailure = detail.error_code || detail.error_summary;
  const hasPartial = detail.status === "completed" && (
    returnValue === null || benchmarkReturn === null || excessReturn === null
  );
  return (
    <Card role="region" aria-label={tl({ zh: "结果概览", en: "Result overview" })}>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base">{detail.status === "completed"
            ? interpretation.title : tl({ zh: "结果概览", en: "Result overview" })}</CardTitle>
          {detail.status !== "completed" && <StatusBadge status={detail.status} />}
        </div>
        {detail.status === "completed" && (
          <p className="text-sm leading-relaxed text-muted-foreground">{interpretation.reason}</p>
        )}
        <p className="text-sm leading-relaxed">
          {sample ? tl({
            zh: "本次使用合成行情，只适合练习读报告，不能推断真实市场表现。",
            en: "Synthetic prices are for practice only. They provide no evidence of real market performance.",
          }) : tl({
            zh: "这是一次冻结输入的研究运行。判断假设是否获支持，请查看对应的正式样本外实验。",
            en: "This study uses frozen inputs. Only the corresponding formal out-of-sample experiment can assess the hypothesis.",
          })}
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        {hasFailure && (
          <div className="rounded-md border border-destructive/30 p-3 text-sm">
            <p className="font-medium text-destructive">{tl({ zh: "运行受阻", en: "Run blocked" })}</p>
            {detail.error_code && <p className="break-all font-mono text-xs">{detail.error_code}</p>}
            {detail.error_summary && <p className="break-words">{detail.error_summary}</p>}
          </div>
        )}
        {hasPartial && (
          <p className="text-sm text-warning">
            {tl({ zh: "已完成的运行缺少部分结果证据。缺失值显示为 —。", en: "The completed run has partial result evidence. Missing values appear as —." })}
          </p>
        )}
        <dl className="grid min-w-0 gap-3 text-sm sm:grid-cols-2 xl:grid-cols-3">
          <div><dt className="text-muted-foreground">{tl({ zh: "策略收益", en: "Strategy return" })}</dt><dd className="font-medium tabular-nums">{formatPercent(returnValue)}</dd></div>
          <div><dt className="text-muted-foreground">{tl({ zh: "基准收益", en: "Benchmark return" })}</dt><dd className="break-all font-medium tabular-nums">{typeof benchmark === "string" ? benchmark : "—"} · {formatPercent(benchmarkReturn)}</dd></div>
          <div><dt className="text-muted-foreground">{tl({ zh: "相对基准", en: "Benchmark comparison" })}</dt><dd className="font-medium tabular-nums">
            {interpretation.comparable
              ? formatPercent(excessReturn)
              : benchmarkReturn === null
                ? tl({ zh: "缺少基准证据，暂不可比", en: "Benchmark evidence missing" })
                : tl({ zh: "证据不足，暂不可比", en: "Insufficient evidence" })}
          </dd></div>
          <div className="sm:col-span-2 xl:col-span-3">
            <dt className="font-medium">{tl({ zh: "从之前的高点最多跌了多少？", en: "How far did the portfolio fall from a previous peak?" })}</dt>
            <dd className="mt-1 text-muted-foreground">{drawdown === null
              ? tl({ zh: "未记录最大回撤，无法判断。", en: "Maximum drawdown is missing." })
              : tl({
                zh: "这段时间最大回撤为 " + (Math.abs(drawdown) * 100).toFixed(2) + "%，未来可能出现更大跌幅。",
                en: "Maximum drawdown was " + (Math.abs(drawdown) * 100).toFixed(2) + "% in this period. Larger declines are possible.",
              })}</dd>
          </div>
          <div><dt className="text-muted-foreground">{tl({ zh: "决策频率", en: "Decision schedule" })}</dt>
            <dd className="font-medium">{cadence}
              {typeof result?.decision_count === "number" && tl({ zh: ` · 实际 ${result.decision_count} 次`, en: ` · ${result.decision_count} decisions` })}
            </dd>
          </div>
          <div><dt className="text-muted-foreground">{tl({ zh: "计划撮合", en: "Planned execution" })}</dt>
            <dd className="font-medium">
              {timing === "next_open" ? tl({ zh: "下一交易日开盘", en: "Next session open" })
                : timing === "next_close" ? tl({ zh: "下一交易日收盘", en: "Next session close" })
                : tl({ zh: "未记录", en: "Not recorded" })}
            </dd>
          </div>
          <div><dt className="text-muted-foreground">{tl({ zh: "账本估值", en: "Valuation" })}</dt>
            <dd className="font-medium">
              {points ? tl({ zh: `每日收盘 · ${points} 天`, en: `Daily close · ${points} days` })
                : tl({ zh: "未归档每日估值", en: "No daily valuations" })}
            </dd>
          </div>
          <div><dt className="text-muted-foreground">{tl({ zh: "决策窗口", en: "Decision window" })}</dt><dd className="font-medium tabular-nums">{typeof start === "string" && typeof end === "string" ? `${start} – ${end}` : "—"}</dd></div>
          <div><dt className="text-muted-foreground">{tl({ zh: "费用口径", en: "Fee policy" })}</dt><dd className="break-all font-medium">
            {feePolicy === "explicit_overrides_v2"
              ? tl({ zh: "逐标的生效费率", en: "Effective fees by instrument" })
              : feePolicy === "explicit_overrides_v1"
              ? tl({ zh: "显式费用覆盖", en: "Explicit fee overrides" })
              : typeof feePolicy === "string" ? feePolicy : tl({ zh: "历史资产规则优先", en: "Legacy asset rules take precedence" })}
          </dd></div>
          <div><dt className="text-muted-foreground">{tl({ zh: "佣金 / 税 / 滑点", en: "Commission / tax / slippage" })}</dt>
            <dd className="font-medium tabular-nums">{amount(result?.commission_paid)} / {amount(result?.tax_paid)} / {amount(result?.slippage_paid)}</dd>
          </div>
        </dl>
        <p className="text-xs text-muted-foreground">
          {points > 0 && tl({
            zh: "账本在实际成交日更新，按交易日收盘价估值。",
            en: "The ledger updates on fill dates and revalues positions at each session close. ",
          })}
          {tl({
            zh: "比较其他运行前，核对冻结发布、窗口、基准及费用口径。",
            en: "Check the frozen release, window, benchmark, and fee policy before comparing runs.",
          })}
        </p>
        {next}
      </CardContent>
    </Card>
  );
}

/**
 * 研究运行页复用已载入的详情，报告聚合页独立使用时共享同一缓存。
 */
export function RunReportView({ runId, detail: supplied }: { runId: string; detail?: ResearchRunSummary }) {
  const { tl, lang } = useT();
  const [params, setParams] = useSearchParams();
  const detailQuery = useQuery({
    queryKey: ["research-runs", "detail", runId],
    queryFn: () => researchRunApi.get(runId),
    enabled: !supplied,
  });
  const detail = supplied ?? detailQuery.data;
  const equityCurve = useMemo(() => getEquityCurve(detail?.result ?? undefined), [detail?.result]);

  if (detailQuery.isLoading) return <LoadingState rows={6} />;
  if (detailQuery.isError) {
    return (
      <ErrorState
        message={errorMessage(detailQuery.error, tl({ zh: "无法加载研究运行结果", en: "Failed to load research run result" }))}
        onRetry={() => detailQuery.refetch()}
      />
    );
  }

  if (!detail) return null;
  const topic = params.get("topic");
  const pickDay = (date: string) => {
    const next = new URLSearchParams(params);
    if (date) next.set("date", date);
    else next.delete("date");
    next.delete("offset");
    next.delete("symbol");
    setParams(next, { replace: true });
    document.getElementById("run-day")?.scrollIntoView?.({ block: "start" });
  };
  const result = detail.result ?? undefined;
  const releases = detail.manifest?.dataset_releases;
  const usesSyntheticData = Array.isArray(releases) && releases.some(
    (release) => release?.artifact_id === "synthetic-starter-v1",
  );

  const metrics: ReportMetrics = {
    total_return: getMetric(result, ["strategy_return", "total_return"], null),
    annual_return: getMetric(result, ["annual_return", "annualized_return"], null),
    sharpe_ratio: getMetric(result, "sharpe_ratio", null),
    max_drawdown: getMetric(result, "max_drawdown", null),
    // 研究运行报告没有胜率字段,缺数据显示「—」而非误导读成 0.00%。
    win_rate: getMetric(result, "win_rate", null),
    total_trades: getMetric(result, ["total_trades", "fill_count"], null),
  };
  const extras: ExtraMetric[] = EXTRA_METRIC_DEFS.filter((d) =>
    hasMetric(result, d.key),
  ).map((d) => ({
    label: tl(d.label),
    value: getMetric(result, d.key),
    format: d.format,
  }));

  return (
    <ReportContent
      metrics={metrics}
      equityCurve={equityCurve}
      extras={extras}
      sourceHref={"/research/runs?" + new URLSearchParams({
        run: detail.run_id, ...(topic?.startsWith("RT-") ? { topic } : {}),
      })}
      sourceLabel={tl({ zh: "研究运行", en: "research run" })}
      sourceId={detail.run_id}
      embedded={!!supplied}
      lead={<RunResultSummary detail={detail} next={
        <nav className="flex flex-wrap gap-x-5 text-sm text-primary underline underline-offset-4" aria-label={tl({ zh: "复核这份报告", en: "Review this report" })}>
          <Link className="inline-flex min-h-11 items-center sm:min-h-8" to={"/research/runs?" + new URLSearchParams({
            run: detail.run_id, inspect: "inputs", ...(topic?.startsWith("RT-") ? { topic } : {}),
          })}>{tl({ zh: "核对本次基准和输入", en: "Check benchmark and inputs" })}</Link>
          {topic?.startsWith("RT-") && (
            <Link className="inline-flex min-h-11 items-center sm:min-h-8" to={"/research/topics?" + new URLSearchParams({ topic, section: "timeline" })}>
              {tl({ zh: "回到课题记录结论", en: "Record findings in the topic" })}
            </Link>
          )}
        </nav>
      } />}
      summary={<>
        <div id="run-periods" className="scroll-mt-3">
          <RunPeriodComparison key={detail.run_id} detail={detail} pickDay={pickDay} />
        </div>
      </>}
      review={{
        runId,
        date: params.get("date") ?? "",
        pickDay,
      }}
      exportBasePath={`/api/research/runs/${encodeURIComponent(detail.run_id)}/report/export`}
      meta={
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {!supplied && <StatusBadge status={detail.status} />}
          {usesSyntheticData && (
            <span className="rounded border border-warning px-2 py-1 font-semibold text-warning">
              {tl({ zh: "合成数据", en: "Synthetic data" })}
            </span>
          )}
          <span className="font-mono">{detail.strategy_kind}</span>
          <span>·</span>
          <span className="font-mono">
            {detail.strategy_id}@v{runVersion(detail) ?? "—"}
          </span>
          <span>·</span>
          <span className="tabular-nums">
            {tl({ zh: "初始资金", en: "Initial capital" })} ¥{formatCurrency(runCapital(detail), 0)}
          </span>
          {detail.completed_at && (
            <>
              <span>·</span>
              <span className="tabular-nums">
                {tl({ zh: "完成", en: "Completed" })} {timeAgo(detail.completed_at, lang)}
              </span>
            </>
          )}
        </div>
      }
    />
  );
}
