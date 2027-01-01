import { useState, useMemo, useCallback, useEffect, useRef } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { Bookmark, ChevronDown } from "lucide-react";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
} from "recharts";
import InfoHint, { HintLabel } from "../components/InfoHint";
import FactorSelectionForm from "../components/FactorSelectionForm";
import StrategyParamForm from "../components/StrategyParamForm";
import { StrategyPresetsPanel } from "./Strategies";
import { PeriodComparison } from "@/components/research/report/PeriodComparison";
import { benchmarkName, matchesPerformance, revealReportSection } from "@/lib/period-performance";
import { Button } from "@/components/ui/button";
import { readWorkbenchState, useWorkbenchState, writeWorkbenchState } from "@/lib/workbench-state";
import { MasterDetailLayout, MasterList, MasterListItem } from "@/components/ui/master-list";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { SelectAllResultsButton } from "../components/selection/SelectAllResultsButton";
import {
  defaultStrategyParams,
  normalizeStrategyParams,
  strategyFieldErrorsFrom,
  type StrategyFieldErrors,
  type StrategyParams,
  validateStrategyParams,
} from "../lib/strategyParams";
import {
  api,
  DEFAULT_FACTOR_SELECTION,
  type BacktestHistoryItem,
  type BacktestRunRequest,
  type FactorSelectionInput,
  isJobRecovering,
  isJobRunning,
} from "../lib/api";
import { INFO_HINTS } from "../lib/infoHints";
import { formatCurrency, formatPercent } from "@/lib/utils";
import { useT, type LocalizedText } from "@/i18n";

const MARKETS: { value: string; label: LocalizedText }[] = [
  { value: "", label: { zh: "全部市场", en: "All markets" } },
  { value: "a_share", label: { zh: "A股", en: "A-shares" } },
  { value: "hk", label: { zh: "港股", en: "HK stocks" } },
  { value: "us", label: { zh: "美股", en: "US stocks" } },
];
const TYPES: { value: string; label: LocalizedText }[] = [
  { value: "", label: { zh: "全部类型", en: "All types" } },
  { value: "stock", label: { zh: "股票", en: "Stocks" } },
  { value: "etf", label: { zh: "ETF", en: "ETF" } },
];

/** 历史条目创建时刻(MM-DD HH:MM):同参数多次运行靠它区分,完整时间戳放 title。 */
function formatHistoryTime(iso: string) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function historyId(value: string | null) {
  const id = Number(value);
  return value && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(id) ? id : null;
}

export default function Backtest() {
  const { tl, lang } = useT();
  const qc = useQueryClient();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [strategy, setStrategy] = useState("ma_cross");
  const [strategyParams, setStrategyParams] = useState<StrategyParams>({});
  const [strategyErrors, setStrategyErrors] = useState<StrategyFieldErrors>({});
  const [selectedSymbols, setSelectedSymbols] = useState<string[]>(["510300.SH"]);
  const [start, setStart] = useState("2024-01-01");
  const [end, setEnd] = useState(new Date().toISOString().slice(0, 10));
  const [capital, setCapital] = useState("100000");
  const [adjust, setAdjust] = useState("qfq");
  const [benchmark, setBenchmark] = useState("");
  const [equalWeight, setEqualWeight] = useState(true);
  const benchmarkCode = benchmark.trim().toUpperCase();
  const benchmarkInvalid = !!benchmarkCode && !/^[A-Z0-9][A-Z0-9._-]{0,31}$/.test(benchmarkCode);
  const [selection, setSelection] = useState<FactorSelectionInput>({
    ...DEFAULT_FACTOR_SELECTION,
  });

  // 费用参数
  const [commissionRate, setCommissionRate] = useState("0.0003");
  const [commissionMin, setCommissionMin] = useState("1");
  const [stampTaxRate, setStampTaxRate] = useState("0.0005");
  const [slippageBps, setSlippageBps] = useState("0");

  // 标的搜索
  const [searchQuery, setSearchQuery] = useState("");
  const [marketFilter, setMarketFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [page, setPage] = useState(0);
  const PAGE_SIZE = 200;

  const resetPage = useCallback(() => setPage(0), []);
  const handleSearch = useCallback((v: string) => { setSearchQuery(v); resetPage(); }, [resetPage]);
  const handleMarket = useCallback((v: string) => { setMarketFilter(v); resetPage(); }, [resetPage]);
  const handleType = useCallback((v: string) => { setTypeFilter(v); resetPage(); }, [resetPage]);

  const [previousHistoryId, setPreviousHistoryId] = useState(() =>
    historyId(readWorkbenchState("backtest:selected-history")));
  // 历史删除的二次确认目标(null=未打开确认弹窗)
  const [deleteTarget, setDeleteTarget] = useState<BacktestHistoryItem | null>(null);
  // 策略预设抽屉(原独立「策略预设」页并入)
  const [presetsOpen, setPresetsOpen] = useState(false);
  // 回测配置卡默认折叠:结果优先,摘要行常驻可一键运行
  const [configOpen, setConfigOpen] = useState(() => searchParams.has("preset") || !!location.state?.strategyDraft);
  const configRef = useRef<HTMLDivElement>(null);
  const showConfiguration = () => {
    setConfigOpen(true);
    requestAnimationFrame(() => revealReportSection(configRef.current));
  };
  // 回测已迁移到统一任务队列(#144):POST /backtest/run 返回 JobOut,前端轮询
  // /api/jobs/{job_id},succeeded 后用 result_ref(run_id) 查历史详情拿 BacktestResult。
  const jobParameter = searchParams.get("job");
  const backtestJobId = jobParameter && /^BJ-[\w-]+$/.test(jobParameter) ? jobParameter : null;

  const strategyQuery = useQuery({
    queryKey: ["strategies"],
    queryFn: api.getStrategies,
  });
  const strategies = strategyQuery.data;
  const backtestStrategies = useMemo(
    () => strategies?.filter((item) => item.supports_backtest) ?? [],
    [strategies],
  );
  const strategyDefinition = useMemo(
    () => backtestStrategies.find((item) => item.kind === strategy),
    [backtestStrategies, strategy],
  );

  const presetParam = searchParams.get("preset");
  const presetId = historyId(presetParam);
  const presetQuery = useQuery({
    queryKey: ["strategy-preset", presetId],
    queryFn: () => api.getStrategyPreset(presetId as number),
    enabled: presetId !== null,
  });
  const requestedPreset = presetQuery.data;
  const requestedPresetDefinition = requestedPreset
    ? backtestStrategies.find((item) => item.kind === requestedPreset.strategy)
    : undefined;
  const appliedConfig = useRef<string | null>(null);

  useEffect(() => {
    if (backtestStrategies.length === 0) return;

    if (requestedPreset) {
      const definition = requestedPresetDefinition;
      const key = `preset:${requestedPreset.id}`;
      if (definition && appliedConfig.current !== key) {
        setStrategy(definition.kind);
        setStrategyParams({
          ...defaultStrategyParams(definition),
          ...requestedPreset.params,
        });
        setStrategyErrors({});
        setSelection(requestedPreset.selection);
        appliedConfig.current = key;
      }
      return;
    }

    const draft = (
      location.state as
        | {
            strategyDraft?: {
              strategy: string;
              params: StrategyParams;
              selection?: FactorSelectionInput;
            };
          }
        | null
    )?.strategyDraft;
    if (draft) {
      const definition = backtestStrategies.find((item) => item.kind === draft.strategy);
      const key = `draft:${draft.strategy}`;
      if (definition && appliedConfig.current !== key) {
        setStrategy(definition.kind);
        setStrategyParams({
          ...defaultStrategyParams(definition),
          ...draft.params,
        });
        setStrategyErrors({});
        setSelection(draft.selection ?? { ...DEFAULT_FACTOR_SELECTION });
        appliedConfig.current = key;
      }
      return;
    }

    if (Object.keys(strategyParams).length === 0 && strategyDefinition && strategyDefinition.params.length) {
      setStrategyParams(defaultStrategyParams(strategyDefinition));
      appliedConfig.current = `default:${strategyDefinition.kind}`;
    }
  }, [
    backtestStrategies,
    location.state,
    requestedPreset,
    requestedPresetDefinition,
    strategyDefinition,
    strategyParams,
  ]);

  const historyQuery = useQuery({
    queryKey: ["backtest-history"],
    queryFn: () => api.getBacktestHistory(30),
    refetchInterval: false,
  });
  const history = historyQuery.data;
  const [historyFilter, setHistoryFilter] = useWorkbenchState("backtest-history:filter", "");
  const term = historyFilter.trim().toLowerCase();
  const exactId = term.startsWith("#") ? historyId(term.slice(1)) : null;
  const filteredHistory = useMemo(() => !term ? history : history?.filter(item => {
    if (exactId) return item.id === exactId;
    const title = strategies?.find(strategy => strategy.kind === item.strategy)?.name;
    return [item.strategy, title, item.start, item.end].some(value => value?.toLowerCase().includes(term))
      || item.symbols.some(code => code.toLowerCase().includes(term));
  }), [term, history, exactId, strategies]);
  const linkedHistory = historyId(searchParams.get("history"));
  const invalidLink = (searchParams.has("history") && !linkedHistory) ||
    (searchParams.has("job") && !backtestJobId) ||
    (searchParams.has("preset") && !presetId) ||
    [linkedHistory, backtestJobId, presetId].filter(Boolean).length > 1;
  const activeHistoryId = backtestJobId || invalidLink ? null : linkedHistory ?? (
    !searchParams.has("preset") && !location.state?.strategyDraft &&
    history?.some(item => item.id === previousHistoryId) ? previousHistoryId : null
  );
  const openHistory = useCallback((id: number | null) => {
    setPreviousHistoryId(id);
    writeWorkbenchState("backtest:selected-history", id ? String(id) : null);
    setSearchParams(id ? { history: String(id) } : {}, { replace: true, state: null });
  }, [setSearchParams]);

  // 标的列表(搜索 + 筛选统一走分页端点)
  const hasSearch = searchQuery.length >= 2;
  const listQuery = useQuery({
    queryKey: ["instruments-list", hasSearch ? searchQuery : "", marketFilter, typeFilter, page],
    queryFn: () =>
      api.getInstruments({
        q: hasSearch ? searchQuery : undefined,
        market: marketFilter || undefined,
        instrument_type: typeFilter || undefined,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
  });

  const listData = listQuery.data;
  const totalCount = listData?.total ?? 0;

  const candidateList = useMemo(() => listData?.items ?? [], [listData]);

  const backtestPreview = useMutation({
    mutationFn: (body: BacktestRunRequest) => api.previewBacktest(body),
    onError: (error) => {
      setConfigOpen(true);
      setStrategyErrors(strategyFieldErrorsFrom(error));
    },
  });
  const runBacktest = useMutation({
    mutationFn: ({ body, checksum }: { body: BacktestRunRequest; checksum: string }) =>
      api.runBacktest(body, checksum),
    onSuccess: (job) => {
      backtestPreview.reset();
      setStrategyErrors({});
      // A reload resumes the existing job via GET only.
      setSearchParams({ job: job.job_id }, { replace: true, state: null });
    },
    onError: (error) => setStrategyErrors(strategyFieldErrorsFrom(error)),
  });

  // 轮询回测任务直到终态。result_ref 是 run_id(数字字符串)。
  const jobQuery = useQuery({
    queryKey: ["job", backtestJobId],
    queryFn: () => api.getJob(backtestJobId as string),
    enabled: Boolean(backtestJobId) && !invalidLink,
    refetchInterval: ({ state }) => isJobRunning(state.data) || isJobRecovering(state.data)
      ? 1500 : false,
  });
  const backtestJob = !invalidLink && jobQuery.data?.kind === "backtest_run" &&
    jobQuery.data.job_id === backtestJobId ? jobQuery.data : undefined;
  const backtestRunId = backtestJob?.status === "succeeded"
    ? historyId(backtestJob.result_ref) : null;

  useEffect(() => {
    if (backtestRunId === null) return;
    openHistory(backtestRunId);
    void qc.invalidateQueries({ queryKey: ["backtest-history"], exact: true });
  }, [backtestRunId, qc, openHistory]);

  // Key by selected ID so a slower request cannot overwrite a newer selection.
  // A deep link can also address a record outside the 30 recent rows.
  const detailQuery = useQuery({
    queryKey: ["backtest-history", activeHistoryId],
    queryFn: async ({ signal }) => {
      const detail = await api.getBacktestHistoryDetail(activeHistoryId as number, signal);
      if (detail.id !== activeHistoryId) throw new Error("backtest_history_mismatch");
      return detail;
    },
    enabled: activeHistoryId !== null,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const result = detailQuery.isError ? undefined : detailQuery.data;
  const restored = useRef<number | null>(null);
  useEffect(() => {
    if (!result) {
      restored.current = null;
      return;
    }
    if (restored.current === result.id) return;
    restored.current = result.id;
    writeWorkbenchState("backtest:selected-history", String(result.id));
    setFillsPage(0);
    setStrategy(result.strategy);
    const definition = backtestStrategies.find((item) => item.kind === result.strategy);
    setStrategyParams(definition
      ? { ...defaultStrategyParams(definition), ...result.params } : result.params);
    setStrategyErrors({});
    setSelectedSymbols(result.symbols);
    setStart(result.start);
    setEnd(result.end);
    setCapital(result.capital);
    setAdjust(result.adjust);
    setSelection(result.selection);
    setBenchmark(result.benchmark_config?.symbol ?? "");
    setEqualWeight(result.benchmark_config?.equal_weight_universe ?? true);
    // Missing historical assumptions must never inherit the previous selection.
    setCommissionRate(result.fee_assumptions?.commission_rate ?? "0.0003");
    setCommissionMin(result.fee_assumptions?.commission_min ?? "1");
    setStampTaxRate(result.fee_assumptions?.stamp_tax_rate ?? "0.0005");
    setSlippageBps(result.fee_assumptions?.slippage_bps ?? "0");
  }, [backtestStrategies, result]);

  const deleteHistory = useMutation({
    mutationFn: async (id: number) => {
      const response = await api.deleteBacktestHistory(id);
      if (!response.ok) throw new Error("backtest_delete_failed");
    },
    onSuccess: (_result, id) => {
      if (String(id) === readWorkbenchState("backtest:selected-history")) {
        writeWorkbenchState("backtest:selected-history", null);
      }
      if (id === activeHistoryId) openHistory(null);
      qc.removeQueries({ queryKey: ["backtest-history", id] });
      setDeleteTarget(null);
      void qc.invalidateQueries({ queryKey: ["backtest-history"], exact: true });
    },
  });

  const toggleSymbol = (code: string) => {
    setSelectedSymbols((prev) =>
      prev.includes(code) ? prev.filter((s) => s !== code) : [...prev, code],
    );
  };

  const selectAllCandidates = useMutation({
    mutationFn: async () => {
      return api.getInstrumentCodes({
        q: hasSearch ? searchQuery : undefined,
        market: marketFilter || undefined,
        instrument_type: typeFilter || undefined,
      });
    },
    onSuccess: (codes) => {
      setSelectedSymbols((prev) => Array.from(new Set([...prev, ...codes])));
    },
  });

  const m = result?.metrics;
  const comparison = result && matchesPerformance(result.performance, result.id, result.start, result.end)
    ? result.performance : null;

  // 交易明细分页:10 条/页;新结果载入时回第一页,越界由 clamp 兜底
  const FILLS_PAGE_SIZE = 10;
  const [fillsPage, setFillsPage] = useState(0);
  const fillsPageCount = Math.max(
    1,
    Math.ceil((result?.fills.length ?? 0) / FILLS_PAGE_SIZE),
  );
  const fillsPageClamped = Math.min(fillsPage, fillsPageCount - 1);
  const backtestRunning = runBacktest.isPending || jobQuery.isLoading || isJobRunning(backtestJob) ||
    isJobRecovering(backtestJob) || backtestRunId !== null;
  const backtestFailed =
    backtestJob && !backtestRunning && backtestJob.status !== "succeeded"
      ? backtestJob
      : null;

  const changeStrategy = (kind: string) => {
    const definition = backtestStrategies.find((item) => item.kind === kind);
    setStrategy(kind);
    setStrategyParams(definition ? defaultStrategyParams(definition) : {});
    setStrategyErrors({});
    runBacktest.reset();
    appliedConfig.current = `manual:${kind}`;
  };

  const startBacktest = () => {
    if (!strategyDefinition || benchmarkInvalid) return;
    const errors = validateStrategyParams(strategyDefinition, strategyParams, lang);
    setStrategyErrors(errors);
    if (Object.keys(errors).length > 0) {
      // 校验失败时展开配置卡,让字段级错误可见(错误展示在 StrategyParamForm 内)
      setConfigOpen(true);
      return;
    }
    runBacktest.reset();
    backtestPreview.mutate({
      strategy,
      symbols: selectedSymbols,
      start,
      end,
      capital,
      adjust,
      ...(benchmarkCode || !equalWeight ? {
        benchmark: { symbol: benchmarkCode || null, equal_weight_universe: equalWeight },
      } : {}),
      params: normalizeStrategyParams(strategyDefinition, strategyParams),
      selection,
      commission_rate: commissionRate,
      commission_min: commissionMin,
      stamp_tax_rate: stampTaxRate,
      slippage_bps: slippageBps,
    });
  };

  // 配置摘要(折叠态也可见):策略名 / 标的数 / 区间 / 资金
  const strategyName = strategyDefinition?.name ?? strategy;
  const previewKind = backtestPreview.data?.request.strategy;
  const previewName = backtestStrategies.find(item => item.kind === previewKind)?.name ?? previewKind;
  const capitalNum = Number(capital);
  const capitalDisplay = Number.isFinite(capitalNum) ? capitalNum.toLocaleString() : capital;
  const commissionFloor = Number(commissionMin);
  const floorThreshold = commissionFloor / Number(commissionRate);
  const floorRatio = 2 * commissionFloor / capitalNum;
  const incompleteHistory = result && (!result.benchmark_config ||
    typeof result.benchmark_config.equal_weight_universe !== "boolean" ||
    result.fee_assumptions?.commission_rate == null || result.fee_assumptions.commission_min == null ||
    result.fee_assumptions.stamp_tax_rate == null || result.fee_assumptions.slippage_bps == null);
  const configSummary = [
    strategyName,
    tl({ zh: `${selectedSymbols.length} 标的`, en: `${selectedSymbols.length} ${selectedSymbols.length === 1 ? "symbol" : "symbols"}` }),
    `${start} ~ ${end}`,
    `¥${capitalDisplay}`,
    benchmarkCode || tl({ zh: "自动基准", en: "Auto benchmark" }),
  ].join(" · ");

  // 回测配置卡(可折叠,默认折叠):摘要行常驻,折叠态也能一键运行
  const configCard = (
    <div ref={configRef} className="scroll-mt-3 rounded-lg border border-border bg-card">
      <div className="flex flex-wrap items-center gap-3 px-4 py-3">
        <button
          type="button"
          onClick={() => setConfigOpen((v) => !v)}
          aria-expanded={configOpen}
          className="flex min-h-11 min-w-0 grow basis-72 flex-wrap items-center gap-2 text-left sm:min-h-9"
        >
          <ChevronDown
            className={`h-4 w-4 shrink-0 text-muted-foreground transition-transform ${
              configOpen ? "" : "-rotate-90"
            }`}
          />
          <h2 className="text-base font-semibold text-foreground">
            {tl({ zh: "回测配置", en: "Backtest Configuration" })}
          </h2>
          <span className="min-w-0 grow basis-56 break-words text-xs leading-5 text-muted-foreground">
            {configSummary}
          </span>
        </button>
        <Button
          size="sm"
          onClick={startBacktest}
          className="min-h-11 max-w-full whitespace-normal max-sm:w-full sm:min-h-9"
          disabled={invalidLink || backtestRunning || jobQuery.isError || backtestPreview.isPending ||
            detailQuery.isLoading || !strategyDefinition || benchmarkInvalid || selectedSymbols.length === 0 ||
            (presetId !== null && !requestedPresetDefinition)}
        >
          {backtestRunning
            ? tl({
                zh: `回测中…${backtestJob?.phase ? `（${backtestJob.phase}）` : ""}`,
                en: `Running…${backtestJob?.phase ? ` (${backtestJob.phase})` : ""}`,
              })
            : backtestPreview.isPending
              ? tl({ zh: "预检中…", en: "Checking…" })
              : tl({ zh: "预检探索回测", en: "Preview Exploratory Backtest" })}
        </Button>
      </div>
      {incompleteHistory && <p className="px-4 pb-3 text-sm text-warning">{tl({
        zh: "这条历史记录未完整保存基准或费用。缺项已用表单默认值填入，请先核对。",
        en: "Archived benchmark or costs are incomplete. Review form defaults used for missing fields.",
      })}</p>}
      {strategyQuery.isError && <ErrorState message={tl({ zh: "无法载入策略", en: "Could not load strategies" })}
        onRetry={() => void strategyQuery.refetch()} />}
      {presetQuery.isError && <ErrorState message={tl({ zh: "无法载入指定预设", en: "Could not load this preset" })}
        onRetry={() => void presetQuery.refetch()} />}
      {(backtestPreview.error || runBacktest.error || backtestFailed) && (
        <div className="space-y-1 px-5 pb-4">
          {backtestPreview.error && <p role="alert" className="text-sm text-destructive">{backtestPreview.error.message}</p>}
          {runBacktest.error && (
            <p className="text-sm text-destructive">{(runBacktest.error as Error).message}</p>
          )}
          {backtestFailed && (
            <p className="text-sm text-destructive">
              {tl({ zh: "回测任务失败: ", en: "Backtest job failed: " })}
              {backtestFailed.error_summary ?? backtestFailed.status}
            </p>
          )}
        </div>
      )}
      {configOpen && (
        <div className="border-t border-border p-5">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <div>
              <HintLabel htmlFor="backtest-strategy" hint={INFO_HINTS.backtest.strategy}>
                {tl({ zh: "策略", en: "Strategy" })}
              </HintLabel>
              <select
                id="backtest-strategy"
                value={strategy}
                onChange={(e) => changeStrategy(e.target.value)}
                className="w-full border border-input bg-card text-foreground rounded px-3 py-2 text-sm"
              >
                {backtestStrategies.map((s) => (
                  <option key={s.kind} value={s.kind}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <HintLabel htmlFor="backtest-start" hint={INFO_HINTS.backtest.startDate}>
                {tl({ zh: "开始", en: "Start" })}
              </HintLabel>
              <input
                id="backtest-start"
                type="date"
                value={start}
                onChange={(e) => setStart(e.target.value)}
                className="w-full border border-input bg-card text-foreground rounded px-3 py-2 text-sm"
              />
            </div>
            <div>
              <HintLabel htmlFor="backtest-end" hint={INFO_HINTS.backtest.endDate}>
                {tl({ zh: "结束", en: "End" })}
              </HintLabel>
              <input
                id="backtest-end"
                type="date"
                value={end}
                onChange={(e) => setEnd(e.target.value)}
                className="w-full border border-input bg-card text-foreground rounded px-3 py-2 text-sm"
              />
            </div>
            <div>
              <HintLabel
                htmlFor="backtest-capital"
                hint={INFO_HINTS.backtest.initialCapital}
              >
                {tl({ zh: "初始资金(¥)", en: "Initial capital (¥)" })}
              </HintLabel>
              <input
                id="backtest-capital"
                type="number"
                value={capital}
                onChange={(e) => setCapital(e.target.value)}
                className="w-full border border-input bg-card text-foreground rounded px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label className="text-sm font-medium" htmlFor="backtest-benchmark">
                {tl({ zh: "对照基准代码（选填）", en: "Benchmark symbol (optional)" })}
              </label>
              <input id="backtest-benchmark" type="text" value={benchmark} maxLength={32}
                placeholder={tl({ zh: "如 000300.SH", en: "e.g. 000300.SH" })}
                className="mt-1 w-full rounded border border-input bg-card px-3 py-2 text-sm"
                aria-invalid={benchmarkInvalid} aria-describedby="benchmark-guide"
                onChange={event => { setBenchmark(event.target.value); setEqualWeight(true); }} />
              <p id="benchmark-guide" className={benchmarkInvalid
                ? "mt-1 text-xs text-destructive" : "mt-1 text-xs leading-5 text-muted-foreground"}>
                {benchmarkInvalid ? tl({ zh: "请填写单个完整代码。", en: "Enter a single symbol." })
                  : benchmarkCode ? tl({
                    zh: "单独读取买入持有行情，不加入候选池。缺数时保留空值。",
                    en: "Read separately for buy and hold. This adds no candidates. Missing prices stay blank.",
                  }) : tl({
                    zh: equalWeight ? "留空时依次取逐期选股池等权、静态池等权或首个有行情的标的。" : "沿用历史设置，跳过静态池等权。",
                    en: equalWeight ? "Auto uses equal-weight selections, then the static universe, then the first symbol with bars." : "Using the archived setting to skip the static universe.",
                  })}
              </p>
            </div>
            <div>
              <label className="text-sm font-medium" htmlFor="backtest-adjust">
                {tl({ zh: "行情口径", en: "Price adjustment" })}
              </label>
              <select id="backtest-adjust" value={adjust}
                onChange={event => setAdjust(event.target.value)}
                className="mt-1 w-full rounded border border-input bg-card px-3 py-2 text-sm">
                <option value="qfq">{tl({ zh: "前复权", en: "Forward adjusted" })} · qfq</option>
                <option value="none">{tl({ zh: "原价", en: "Unadjusted" })} · none</option>
                {!["none", "qfq"].includes(adjust) && <option value={adjust}>{adjust}</option>}
              </select>
              <p className="mt-1 text-xs leading-5 text-muted-foreground">{tl({
                zh: "探索回测按数据源可用行情回放。原价回放不自动补记分红送股。",
                en: "Replay uses available bars. Raw prices do not add dividend or bonus-share cash flows.",
              })}</p>
            </div>
          </div>

          {requestedPreset && requestedPresetDefinition && (
            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-primary/10 px-3 py-2 text-sm text-primary">
              <span>
                {tl({ zh: "已载入策略预设：", en: "Strategy preset loaded: " })}
                <strong>{requestedPreset.name}</strong>
              </span>
              <span className="text-xs text-primary">{tl({ zh: "仅用于本次回测配置", en: "Applied to this backtest only" })}</span>
            </div>
          )}
          {requestedPreset && !requestedPresetDefinition && (
            <p className="mt-4 rounded-md bg-warning/10 px-3 py-2 text-sm text-warning">
              {tl({ zh: "预设“", en: 'Preset "' })}
              {requestedPreset.name}
              {tl({ zh: "”依赖实时时钟事件，当前回测引擎无法运行。", en: '" relies on real-time clock events, which the current backtest engine cannot run.' })}
            </p>
          )}

          {strategyDefinition && (
            <div className="mt-4 border-t border-border pt-4">
              <div className="mb-3 flex items-center gap-1">
                <h3 className="text-sm font-semibold text-muted-foreground">{tl({ zh: "策略参数", en: "Strategy Parameters" })}</h3>
                <InfoHint content={INFO_HINTS.backtest.strategyParams} />
              </div>
              <StrategyParamForm
                definition={strategyDefinition}
                values={strategyParams}
                onChange={(next) => {
                  setStrategyParams(next);
                  setStrategyErrors({});
                  runBacktest.reset();
                }}
                errors={strategyErrors}
                disabled={backtestRunning}
              />
            </div>
          )}

          <FactorSelectionForm
            value={selection}
            onChange={(next) => {
              setSelection(next);
              runBacktest.reset();
            }}
          />

          {/* Fee params */}
          <details className="mt-3">
            <summary className="text-sm text-muted-foreground cursor-pointer hover:text-muted-foreground">
              {tl({ zh: "费用参数(佣金 / 印花税 / 滑点)", en: "Fee Parameters (commission / stamp tax / slippage)" })}
            </summary>
            <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <div>
                <HintLabel
                  htmlFor="backtest-commission-rate"
                  hint={INFO_HINTS.backtest.commissionRate}
                  labelClassName="text-xs text-muted-foreground"
                >
                  {tl({ zh: "佣金率（小数）", en: "Commission rate (decimal)" })}
                </HintLabel>
                <input
                  id="backtest-commission-rate"
                  type="number"
                  step="0.0001"
                  value={commissionRate}
                  onChange={(e) => setCommissionRate(e.target.value)}
                  className="w-full border border-input bg-card text-foreground rounded px-2 py-1.5 text-sm"
                  placeholder={tl({ zh: "0.0003 = 万3", en: "0.0003 = 0.03%" })}
                />
              </div>
              <div>
                <HintLabel
                  htmlFor="backtest-minimum-commission"
                  hint={INFO_HINTS.backtest.minimumCommission}
                  labelClassName="text-xs text-muted-foreground"
                >
                  {tl({ zh: "最低佣金(¥)", en: "Minimum commission (¥)" })}
                </HintLabel>
                <input
                  id="backtest-minimum-commission"
                  type="number"
                  value={commissionMin}
                  onChange={(e) => setCommissionMin(e.target.value)}
                  className="w-full border border-input bg-card text-foreground rounded px-2 py-1.5 text-sm"
                  placeholder="1"
                />
              </div>
              <div>
                <HintLabel
                  htmlFor="backtest-stamp-tax"
                  hint={INFO_HINTS.backtest.stampTax}
                  labelClassName="text-xs text-muted-foreground"
                >
                  {tl({ zh: "印花税(万N,卖出)", en: "Stamp tax (per 10k, sell only)" })}
                </HintLabel>
                <input
                  id="backtest-stamp-tax"
                  type="number"
                  step="0.0001"
                  value={stampTaxRate}
                  onChange={(e) => setStampTaxRate(e.target.value)}
                  className="w-full border border-input bg-card text-foreground rounded px-2 py-1.5 text-sm"
                  placeholder={tl({ zh: "0.0005 = 万5, ETF 填 0", en: "0.0005 = 0.05%, enter 0 for ETF" })}
                />
              </div>
              <div>
                <HintLabel
                  htmlFor="backtest-slippage"
                  hint={INFO_HINTS.backtest.slippage}
                  labelClassName="text-xs text-muted-foreground"
                >
                  {tl({ zh: "滑点(bps)", en: "Slippage (bps)" })}
                </HintLabel>
                <input
                  id="backtest-slippage"
                  type="number"
                  value={slippageBps}
                  onChange={(e) => setSlippageBps(e.target.value)}
                  className="w-full border border-input bg-card text-foreground rounded px-2 py-1.5 text-sm"
                  placeholder="0"
                />
              </div>
            </div>
            <p className="text-xs text-muted-foreground/70 mt-1">
              {tl({
                zh: "佣金取成交额乘费率与最低佣金的较大值。请按所选资产核对卖出税和滑点。",
                en: "Commission is the larger of the minimum and notional times the rate. Check sell tax and slippage for these assets.",
              })}
            </p>
          </details>
          {commissionFloor > 0 && capitalNum > 0 && Number.isFinite(floorRatio) &&
            Number.isFinite(floorThreshold) && floorThreshold > 0 && (
            <p className="mt-2 text-xs leading-5 text-muted-foreground">{tl({
              zh: `按当前输入，单笔低于 ¥${formatCurrency(floorThreshold)} 时适用最低佣金。各买卖一次至少 ¥${formatCurrency(commissionFloor * 2)}，占本金 ${(floorRatio * 100).toFixed(3)}%。按 A 股 100 股一手试算时，请另留费用。`,
              en: `Below ¥${formatCurrency(floorThreshold)} per trade the minimum applies. One buy and one sell cost at least ¥${formatCurrency(commissionFloor * 2)} (${(floorRatio * 100).toFixed(3)}% of capital) in commissions. Allow for fees when sizing 100-share A-share lots.`,
            })}</p>
          )}

          {/* Symbol selector */}
          {listQuery.isError && <ErrorState className="mt-3 p-3"
            message={tl({ zh: "标的目录未能载入。已选代码不变。", en: "Could not load symbols. The selection is unchanged." })}
            onRetry={() => void listQuery.refetch()} />}
          <SymbolSelector
            searchQuery={searchQuery}
            setSearchQuery={handleSearch}
            marketFilter={marketFilter}
            setMarketFilter={handleMarket}
            typeFilter={typeFilter}
            setTypeFilter={handleType}
            candidates={candidateList}
            totalCount={totalCount}
            page={page}
            pageSize={PAGE_SIZE}
            onPageChange={setPage}
            selectedSymbols={selectedSymbols}
            toggleSymbol={toggleSymbol}
            selectAllCandidates={selectAllCandidates}
            clearSelection={() => setSelectedSymbols([])}
            onSymbolsLoaded={(codes) => setSelectedSymbols(codes)}
          />

        </div>
      )}
    </div>
  );

  // 结果区:指标卡 / 候选池审计 / 权益曲线 / 成交明细(主列首位,配置卡之前)
  const resultsSection = m && result ? (
    <>
            <section className="space-y-3 rounded-lg border bg-card p-4" aria-label={tl({ zh: "探索回测结果", en: "Exploratory backtest results" })}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold">{tl({ zh: "探索回测结果", en: "Exploratory backtest results" })} · #{result.id}</h2>
                <Button variant="outline" size="sm" className="min-h-11 sm:min-h-8" onClick={showConfiguration}>
                  {tl({ zh: "查看或修改配置", en: "Review configuration" })}
                </Button>
              </div>
              <p className="break-words text-sm">{result.strategy} · {result.start} – {result.end} · ¥{formatCurrency(Number(result.capital))} · {result.adjust}</p>
              <p className="break-words text-sm text-muted-foreground">{result.symbols.slice(0, 6).join(" · ")}
                {result.symbols.length > 6 && tl({ zh: ` 等 ${result.symbols.length} 个标的`, en: ` … ${result.symbols.length} symbols total` })}
              </p>
              <dl className="grid gap-2 text-sm sm:grid-cols-3">
                <div><dt className="text-muted-foreground">{tl({ zh: "期末权益", en: "Final equity" })}</dt><dd className="tabular-nums">¥{formatCurrency(Number(m.final_equity))}</dd></div>
                <div><dt className="text-muted-foreground">{tl({ zh: "实际基准来源", en: "Benchmark used" })}</dt>
                  <dd className="break-all">{m.benchmark_return == null ? tl({ zh: "基准证据缺失", en: "Benchmark evidence missing" })
                    : tl(benchmarkName(m.benchmark_source, result.benchmark_config?.symbol))}</dd></div>
                <div><dt className="text-muted-foreground">{tl({ zh: "已计佣金 / 印花税", en: "Commission / stamp tax paid" })}</dt><dd className="tabular-nums">{m.commission_paid ?? "—"} / {m.stamp_tax_paid ?? "—"}</dd></div>
              </dl>
              <p className="text-xs leading-5 text-muted-foreground">
                {tl({ zh: "探索回测仅供历史复盘。", en: "Exploratory results are historical. " })}
                <Link className="text-primary underline" to="/research/experiments">{tl({ zh: "查看正式 OOS 实验", en: "Review formal OOS experiments" })}</Link>
              </p>
            </section>
            {comparison ? <PeriodComparison key={result.id} data={comparison} /> : (
              <p className="text-sm text-muted-foreground">{tl({
                zh: "这份归档暂时无法核对逐年表现。下方为原始全期指标。",
                en: "Yearly comparison is unavailable. Original full-period metrics follow.",
              })} {tl({ zh: "归档基准收益", en: "Archived benchmark return" })} {formatPercent(m.benchmark_return)}
                {" · "}{tl({ zh: "超额收益", en: "Excess return" })} {formatPercent(m.benchmark_return == null ? null : m.excess_return)}
              </p>
            )}
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <MetricCard label={tl({ zh: "总收益", en: "Total return" })} value={formatPercent(m.total_return)} positive={m.total_return >= 0} />
              <MetricCard label={tl({ zh: "日历年化", en: "Calendar CAGR" })} value={formatPercent(m.annualized_return)} positive={m.annualized_return >= 0} />
              <MetricCard label={tl({ zh: "夏普", en: "Sharpe" })} value={m.sharpe_ratio?.toFixed(2) ?? "—"} />
              <MetricCard label={tl({ zh: "最大回撤", en: "Max drawdown" })} value={formatPercent(m.max_drawdown)} positive={false} />
              <MetricCard
                label={m.win_rate_version === "fifo_symbol_net_v2"
                  ? tl({ zh: "扣费胜率", en: "Net win rate" })
                  : tl({ zh: "历史胜率", en: "Legacy win rate" })}
                value={m.win_rate == null ? "—" : `${(m.win_rate * 100).toFixed(1)}%`}
              />
              <MetricCard label={tl({ zh: "交易次数", en: "Trades" })} value={String(m.trade_count ?? "—")} />
              <MetricCard label={tl({ zh: "换手率", en: "Turnover" })} value={m.turnover?.toFixed(2) ?? "—"} />
              <MetricCard label={tl({ zh: "零利率夏普", en: "Sharpe at 0%" })} value={m.sharpe_rf0?.toFixed(2) ?? "—"} />
            </div>

            <p className="text-sm text-muted-foreground">
              {m.risk_free_annual == null ? tl({
                zh: "这份历史记录没有保存夏普的利率假设，跨版本比较请谨慎。",
                en: "This record lacks the Sharpe rate assumption. Use caution when comparing versions. ",
              }) : tl({
                zh: `归档夏普采用年利率 ${formatPercent(m.risk_free_annual)} 和总体标准差。零利率夏普用样本标准差，与正式研究的日频口径一致。`,
                en: `Archived Sharpe uses ${formatPercent(m.risk_free_annual)} annually and population deviation. Sharpe at 0% uses sample deviation, matching daily research reports. `,
              })}
              {m.win_rate_version === "fifo_symbol_net_v2"
                ? tl({
                  zh: `${m.realized_pairs ? `盈利 ${m.profitable_pairs} / ${m.realized_pairs} 个已平仓配对。` : "尚无已平仓配对。"}同一标的按买入先后配对，每次部分平仓单独计数，扣除双边佣金和税费。成交价已含滑点。`,
                  en: `${m.realized_pairs ? `${m.profitable_pairs} / ${m.realized_pairs} profitable pairs.` : "No realized pairs yet."} FIFO by symbol, counting each partial match separately after commissions and taxes. Fill prices include slippage.`,
                })
                : tl({
                  zh: "旧版胜率未扣费，跨标的成交可能错配。请重新回测后再比较。",
                  en: "Legacy rates exclude fees and may mix symbols. Rerun before comparing.",
                })}
            </p>
            {result.selection_snapshots.length > 0 && (
              <div className="rounded-lg border border-border bg-card p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-lg font-semibold text-foreground">{tl({ zh: "候选池审计", en: "Candidate Pool Audit" })}</h2>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {tl({
                        zh: `因子版本 ${result.factor_version} · ${result.selection_snapshots.length} 个日快照`,
                        en: `Factor version ${result.factor_version} · ${result.selection_snapshots.length} daily snapshots`,
                      })}
                    </p>
                  </div>
                  <span className="rounded-full bg-secondary px-2.5 py-1 text-xs text-muted-foreground">
                    {tl({ zh: "数据版本已归档", en: "Data versions archived" })}
                  </span>
                </div>
                <div className="mt-4 max-h-56 divide-y divide-border overflow-y-auto">
                  {result.selection_snapshots.map((snapshot) => {
                    const count = "selected_symbol_count" in snapshot
                      ? snapshot.selected_symbol_count : snapshot.selected_symbols.length;
                    return <div
                      key={snapshot.checksum}
                      className="grid gap-1 py-2 text-sm sm:grid-cols-[7rem_7rem_1fr]"
                    >
                      <span className="font-mono text-xs text-muted-foreground">
                        {snapshot.effective_date}
                      </span>
                      <span
                        className={
                          snapshot.status === "published"
                            ? "text-success"
                            : "text-warning"
                        }
                      >
                        {snapshot.status === "published" ? tl({ zh: "已发布", en: "Published" }) : tl({ zh: "跳过调仓", en: "Rebalance skipped" })}
                      </span>
                      <span className="text-foreground">
                        {snapshot.status === "published"
                          ? tl({
                              zh: `${count} 个标的`,
                              en: `${count} symbols`,
                            })
                          : snapshot.skip_reason}
                      </span>
                    </div>;
                  })}
                </div>
              </div>
            )}

            {result.equity_curve.length > 0 && (
              <div className="rounded-lg border border-border bg-card p-5">
                <h2 className="text-lg font-semibold mb-4">{tl({ zh: "权益曲线", en: "Equity Curve" })}</h2>
                <ResponsiveContainer width="100%" height={350}>
                  <LineChart data={result.equity_curve}>
                    <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" />
                    <XAxis dataKey="date" tick={{ fontSize: 11 }} interval="preserveStartEnd" />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip
                      formatter={(v) =>
                        `¥${Number(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`
                      }
                    />
                    <Legend />
                    <Line type="monotone" dataKey="equity" stroke="hsl(var(--chart-1))" name={tl({ zh: "策略", en: "Strategy" })} dot={false} strokeWidth={2} />
                    {result.equity_curve.some((p) => p.benchmark != null) && (
                      <Line type="monotone" dataKey="benchmark" stroke="hsl(var(--muted-foreground))" name={tl(benchmarkName(m.benchmark_source, result.benchmark_config?.symbol))} dot={false} strokeWidth={1.5} strokeDasharray="5 5" />
                    )}
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}

            {result.fills.length > 0 && (
              <div className="rounded-lg border border-border bg-card">
                <div className="px-5 py-3 border-b">
                  <h2 className="text-lg font-semibold">{tl({ zh: "交易明细", en: "Fills" })} ({result.fills.length})</h2>
                </div>
                <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-background text-muted-foreground">
                    <tr>
                      <th className="px-4 py-2 text-left">{tl({ zh: "日期", en: "Date" })}</th>
                      <th className="px-4 py-2 text-left">{tl({ zh: "标的", en: "Symbol" })}</th>
                      <th className="px-4 py-2 text-left">{tl({ zh: "方向", en: "Side" })}</th>
                      <th className="px-4 py-2 text-right">{tl({ zh: "数量", en: "Quantity" })}</th>
                      <th className="px-4 py-2 text-right">{tl({ zh: "价格", en: "Price" })}</th>
                      <th className="px-4 py-2 text-right">{tl({ zh: "佣金", en: "Commission" })}</th>
                      <th className="px-4 py-2 text-right">{tl({ zh: "税费", en: "Tax" })}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.fills
                      .slice(
                        fillsPageClamped * FILLS_PAGE_SIZE,
                        (fillsPageClamped + 1) * FILLS_PAGE_SIZE,
                      )
                      .map((f, i) => (
                      <tr key={fillsPageClamped * FILLS_PAGE_SIZE + i} className="border-t">
                        <td className="px-4 py-2 text-muted-foreground">{f.date}</td>
                        <td className="px-4 py-2 font-mono">{f.symbol}</td>
                        <td className={`px-4 py-2 ${f.side === "buy" ? "text-up" : "text-down"}`}>
                          {f.side === "buy" ? tl({ zh: "买入", en: "Buy" }) : tl({ zh: "卖出", en: "Sell" })}
                        </td>
                        <td className="px-4 py-2 text-right">{f.quantity}</td>
                        <td className="px-4 py-2 text-right font-mono">{Number(f.price).toFixed(2)}</td>
                        <td className="px-4 py-2 text-right text-muted-foreground">{Number(f.commission).toFixed(2)}</td>
                        <td className="px-4 py-2 text-right text-muted-foreground">{f.tax == null ? "—" : Number(f.tax).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
                {fillsPageCount > 1 && (
                  <div className="flex items-center justify-end gap-2 border-t px-4 py-2 text-xs text-muted-foreground">
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-7 px-2"
                      disabled={fillsPageClamped === 0}
                      onClick={() => setFillsPage(fillsPageClamped - 1)}
                    >
                      {tl({ zh: "上一页", en: "Prev" })}
                    </Button>
                    <span className="tabular-nums">
                      {tl({
                        zh: `第 ${fillsPageClamped + 1} / ${fillsPageCount} 页`,
                        en: `Page ${fillsPageClamped + 1} / ${fillsPageCount}`,
                      })}
                    </span>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-7 px-2"
                      disabled={fillsPageClamped >= fillsPageCount - 1}
                      onClick={() => setFillsPage(fillsPageClamped + 1)}
                    >
                      {tl({ zh: "下一页", en: "Next" })}
                    </Button>
                  </div>
                )}
              </div>
            )}
    </>
  ) : null;

  const heading = {
    title: tl({ zh: "回测", en: "Backtest" }),
    description: tl({
      zh: "回放历史行情，比较策略、基准和现金。",
      en: "Compare historical returns with a benchmark and cash.",
    }),
    actions: (
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" className="gap-1.5" onClick={() => setPresetsOpen(true)}>
          <Bookmark className="h-4 w-4" />
          {tl({ zh: "策略预设", en: "Strategy presets" })}
        </Button>
      </div>
    ),
  };

  return (
    <>
      <MasterDetailLayout
        storageKey="backtest"
        heading={heading}
        detailKey={activeHistoryId}
        linkedDetail={activeHistoryId?.toString() ?? backtestJobId}
        initialDetail
        sidebar={
          <MasterList
            listKey="backtest-history"
            title={tl({ zh: "回测历史", en: "Backtest History" })}
            count={filteredHistory?.length}
            toolbar={
              <div className="space-y-2">
                <input type="search" aria-label={tl({ zh: "筛选回测历史", en: "Filter backtest history" })}
                  className="min-h-11 w-full rounded-md border border-input bg-background px-2 text-sm sm:min-h-9"
                  placeholder={tl({ zh: "代码、策略、日期或 #编号", en: "Symbol, strategy, date or #ID" })}
                  value={historyFilter} onChange={event => setHistoryFilter(event.target.value)} />
                <p className="text-xs leading-5 text-muted-foreground">
                  {tl({
                    zh: "筛选最近 30 条成功记录，输入 #编号 可查更早的回测。",
                    en: "Filter the last 30 successful runs. Use #ID for older records. ",
                  })}
                  <Link to="/jobs?kind=backtest_run&status=failed" className="text-primary underline">{tl({ zh: "查失败任务", en: "See failed jobs" })}</Link>
                </p>
              </div>
            }
          >
            {historyQuery.isLoading ? (
              <LoadingState rows={3} />
            ) : historyQuery.isError && !history ? (
              <ErrorState
                message={tl({ zh: "无法加载回测历史", en: "Could not load backtest history" })}
                onRetry={() => void historyQuery.refetch()}
              />
            ) : filteredHistory?.length ? (
              filteredHistory.map((h) => (
                <HistoryCard
                  key={h.id}
                  item={h}
                  active={h.id === activeHistoryId}
                  loading={detailQuery.isLoading && activeHistoryId === h.id}
                  onClick={() => openHistory(h.id)}
                  onDelete={() => { deleteHistory.reset(); setDeleteTarget(h); }}
                />
              ))
            ) : exactId ? (
              <MasterListItem selected={activeHistoryId === exactId} onClick={() => openHistory(exactId)}>
                {tl({ zh: "按编号查回测", en: "Look up backtest" })} #{exactId}
              </MasterListItem>
            ) : term ? (
              <EmptyState title={tl({ zh: "没有匹配的回测", en: "No matching runs" })}
                action={<Button variant="outline" size="sm" onClick={() => setHistoryFilter("")}>
                  {tl({ zh: "清除筛选", en: "Clear filter" })}
                </Button>} />
            ) : (
              <EmptyState title={tl({ zh: "暂无历史记录", en: "No history yet" })} />
            )}
          </MasterList>
        }
      >
        <div className="flex min-w-0 flex-col gap-6">
          {backtestJobId && <Link to={"/jobs?" + new URLSearchParams({ job: backtestJobId })}
            className="break-all text-sm text-primary underline">{tl({ zh: "查看回测任务", en: "View backtest job" })} · {backtestJobId}</Link>}
          {(invalidLink || (jobQuery.data && !backtestJob) ||
            (backtestJob?.status === "succeeded" && !backtestRunId)) && (
            <EmptyState title={tl({ zh: "找不到对应的回测结果", en: "Backtest result unavailable" })}
              action={<Button variant="outline" onClick={() => openHistory(null)}>
                {tl({ zh: "返回回测配置", en: "Back to setup" })}
              </Button>} />
          )}
          {jobQuery.isError && <ErrorState title={tl({ zh: "无法读取任务进度", en: "Job status unavailable" })}
            message={tl({ zh: "重试只读取原任务，不会重复提交。", en: "Retrying reads the same job without resubmitting." })}
            onRetry={() => void jobQuery.refetch()} />}
          {detailQuery.isLoading && <LoadingState rows={4} />}
          {detailQuery.isError && <ErrorState
            title={tl({ zh: "无法读取回测记录", en: "Backtest record unavailable" })}
            message={tl({ zh: `请重试或从列表选择其他记录。当前编号 #${activeHistoryId}`, en: `Retry #${activeHistoryId} or choose a different record.` })}
            onRetry={() => void detailQuery.refetch()} />}
          {resultsSection}
          {configCard}
          {!m && !invalidLink && !jobQuery.isError && !detailQuery.isLoading && !detailQuery.isError &&
            (!backtestJobId || backtestRunning) && (
            <EmptyState
              title={
                backtestRunning
                  ? tl({ zh: "回测运行中…", en: "Backtest running…" })
                  : tl({ zh: "尚无回测结果", en: "No backtest result yet" })
              }
              description={
                backtestRunning
                  ? tl({
                      zh: `任务已进入统一队列${backtestJob?.phase ? `（${backtestJob.phase}）` : ""},完成后结果会自动展示;可在「任务中心」跟踪进度。`,
                      en: `The job is in the unified queue${backtestJob?.phase ? ` (${backtestJob.phase})` : ""}; the result will appear here when it completes. Track progress in the Task Center.`,
                    })
                  : tl({
                      zh: "先核对标的、日期和费用，再预检并确认启动。也可以打开历史记录查看逐年表现。",
                      en: "Review symbols, dates and costs, then preview and confirm. Or open a past run to compare yearly returns.",
                    })
              }
              action={!backtestRunning && !configOpen && (
                <Button variant="outline" onClick={showConfiguration}>
                  {tl({ zh: "设置回测参数", en: "Configure backtest" })}
                </Button>
              )}
            />
          )}
        </div>
      </MasterDetailLayout>

      <Dialog open={!!backtestPreview.data} onOpenChange={(open) => {
        if (!open && !runBacktest.isPending) backtestPreview.reset();
      }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{tl({ zh: "核对探索回测输入", en: "Review Exploratory Backtest Inputs" })}</DialogTitle>
            <DialogDescription>{tl({
              zh: "按所选数据源与历史窗口纸面撮合。预检锁定选股批次与运行参数，行情源在任务执行时读取。",
              en: "Paper matching uses this source and historical window. Preflight pins selection batches and parameters. Bars are read when the job runs.",
            })}</DialogDescription>
          </DialogHeader>
          {backtestPreview.data && (
            <dl className="space-y-2 text-sm">
              <div><dt className="text-muted-foreground">{tl({ zh: "策略与口径", en: "Strategy and rules" })}</dt>
                <dd>{previewName} · {backtestPreview.data.matching.matching_model_version} / {backtestPreview.data.matching.asset_rules_version}</dd></div>
              <div><dt className="text-muted-foreground">{tl({ zh: "数据来源与窗口", en: "Source and window" })}</dt>
                <dd>{backtestPreview.data.provider_name} · {backtestPreview.data.request.start} – {backtestPreview.data.request.end}</dd></div>
              {Object.keys(backtestPreview.data.request.selection.dataset_versions).length > 0 && (
                <div><dt className="text-muted-foreground">{tl({ zh: "选股数据版本", en: "Selection data versions" })}</dt>
                  <dd className="break-words">{Object.entries(backtestPreview.data.request.selection.dataset_versions)
                    .map(([name, version]) => `${name} · ${version}`).join(" / ")}</dd></div>
              )}
              <div><dt className="text-muted-foreground">{tl({ zh: "基准（配置）", en: "Configured benchmark" })}</dt>
                <dd>{backtestPreview.data.benchmark.symbol ?? tl({ zh: "自动选择，实际来源见结果", en: "Automatic. Check the source in results." })}</dd></div>
              <div><dt className="text-muted-foreground">{tl({ zh: "资金与标的", en: "Capital and symbols" })}</dt>
                <dd className="break-words">¥{formatCurrency(Number(backtestPreview.data.request.capital))} · {backtestPreview.data.request.symbols.slice(0, 4).join(", ")}
                  {backtestPreview.data.request.symbols.length > 4 && " …"} ({backtestPreview.data.request.symbols.length}) · {backtestPreview.data.request.adjust ?? "qfq"}</dd></div>
              <div><dt className="text-muted-foreground">{tl({ zh: "佣金率 / 最低佣金 / 卖出税 / 滑点", en: "Commission rate / minimum / sell tax / slippage" })}</dt>
                <dd className="tabular-nums">{backtestPreview.data.request.commission_rate} / {backtestPreview.data.request.commission_min} / {backtestPreview.data.request.stamp_tax_rate} / {backtestPreview.data.request.slippage_bps} bps</dd></div>
            </dl>
          )}
          {runBacktest.error && <p className="text-sm text-destructive" role="alert">{runBacktest.error.message}</p>}
          <DialogFooter>
            <Button variant="outline" disabled={runBacktest.isPending} onClick={() => backtestPreview.reset()}>
              {tl({ zh: "返回修改", en: "Back to Configuration" })}
            </Button>
            <Button disabled={runBacktest.isPending || runBacktest.isError} onClick={() => {
              if (backtestPreview.variables && backtestPreview.data) {
                runBacktest.mutate({ body: backtestPreview.variables, checksum: backtestPreview.data.preview_checksum });
              }
            }}>
              {tl({ zh: "确认启动探索回测", en: "Start Exploratory Backtest" })}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除二次确认:取消不发请求 */}
      <Dialog open={!!deleteTarget} onOpenChange={(v) => !v && setDeleteTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{tl({ zh: "确认删除回测记录", en: "Delete backtest record" })}</DialogTitle>
            <DialogDescription>
              {tl({
                zh: "删除后该记录不再出现在回测历史中,行情缓存与数据发布不受影响。",
                en: "The record will no longer appear in backtest history; bar caches and data releases are unaffected.",
              })}
            </DialogDescription>
          </DialogHeader>
          {deleteTarget && (
            <div className="space-y-2 rounded-lg bg-muted/50 p-3 text-sm">
              <div className="flex justify-between">
                <span className="text-muted-foreground">{tl({ zh: "策略", en: "Strategy" })}</span>
                <span className="font-mono">{deleteTarget.strategy}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">{tl({ zh: "标的数", en: "Symbols" })}</span>
                <span className="tabular-nums">{deleteTarget.symbols.length}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">{tl({ zh: "区间", en: "Window" })}</span>
                <span className="tabular-nums">
                  {deleteTarget.start.slice(0, 10)} ~ {deleteTarget.end.slice(0, 10)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">{tl({ zh: "创建时间", en: "Created" })}</span>
                <span className="tabular-nums">{new Date(deleteTarget.created_at).toLocaleString()}</span>
              </div>
            </div>
          )}
          {deleteHistory.isError && <p role="alert" className="text-sm text-destructive">
            {tl({ zh: "未能删除记录，请重试。", en: "Could not delete this record. Please retry." })}
          </p>}
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDeleteTarget(null)}
              disabled={deleteHistory.isPending}
            >
              {tl({ zh: "取消", en: "Cancel" })}
            </Button>
            <Button
              variant="destructive"
              onClick={() => deleteTarget && deleteHistory.mutate(deleteTarget.id)}
              disabled={deleteHistory.isPending}
            >
              {deleteHistory.isPending
                ? tl({ zh: "删除中…", en: "Deleting…" })
                : tl({ zh: "确认删除", en: "Delete" })}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Sheet open={presetsOpen} onOpenChange={setPresetsOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-2xl">
          <SheetHeader>
            <SheetTitle>{tl({ zh: "策略预设", en: "Strategy presets" })}</SheetTitle>
            <SheetDescription>
              {tl({
                zh: "内置策略的参数预设库;选择预设后点「带入回测」即可填充到当前配置。",
                en: "Parameter presets for built-in strategies; pick one and press \"Load into backtest\" to fill the current configuration.",
              })}
            </SheetDescription>
          </SheetHeader>
          <div className="pb-6">
            <StrategyPresetsPanel onLoadedPreset={() => setPresetsOpen(false)} />
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}

// ---- Symbol selector with search + filter + watchlist ----
function SymbolSelector({
  searchQuery,
  setSearchQuery,
  marketFilter,
  setMarketFilter,
  typeFilter,
  setTypeFilter,
  candidates,
  totalCount,
  page,
  pageSize,
  onPageChange,
  selectedSymbols,
  toggleSymbol,
  selectAllCandidates,
  clearSelection,
  onSymbolsLoaded,
}: {
  searchQuery: string;
  setSearchQuery: (v: string) => void;
  marketFilter: string;
  setMarketFilter: (v: string) => void;
  typeFilter: string;
  setTypeFilter: (v: string) => void;
  candidates: { code: string; name: string; market: string; instrument_type: string }[];
  totalCount: number;
  page: number;
  pageSize: number;
  onPageChange: (p: number) => void;
  selectedSymbols: string[];
  toggleSymbol: (code: string) => void;
  selectAllCandidates: { mutate: () => void; isPending: boolean };
  clearSelection: () => void;
  onSymbolsLoaded: (codes: string[]) => void;
}) {
  const { tl } = useT();
  const qc = useQueryClient();
  const [showWatchlist, setShowWatchlist] = useState(false);
  const [newWlName, setNewWlName] = useState("");

  const { data: watchlists } = useQuery({
    queryKey: ["watchlists"],
    queryFn: api.getWatchlists,
    enabled: showWatchlist,
  });

  const createWl = useMutation({
    mutationFn: (name: string) => api.createWatchlist({ name }),
    onSuccess: (wl) => {
      if (selectedSymbols.length > 0) {
        return api.addWatchlistSymbols(wl.id, selectedSymbols);
      }
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["watchlists"] });
      setNewWlName("");
    },
  });

  const loadWl = useMutation({
    mutationFn: (id: number) => api.getWatchlist(id),
    onSuccess: (detail) => onSymbolsLoaded(detail.symbols),
  });

  const totalPages = Math.max(1, Math.ceil(totalCount / pageSize));
  const rangeStart = totalCount > 0 ? page * pageSize + 1 : 0;
  const rangeEnd = Math.min((page + 1) * pageSize, totalCount);

  // 选中的标的中,当前页有几个
  const currentPageCodes = new Set(candidates.map((c) => c.code));
  const selectedOnPage = selectedSymbols.filter((c) => currentPageCodes.has(c)).length;

  return (
    <div className="mt-4 border rounded-lg p-4 bg-background">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1 text-sm font-medium text-muted-foreground">
          <span>
            {tl({ zh: "标的选择", en: "Symbol Selection" })}{" "}
            <span className="font-normal text-muted-foreground/70">({selectedSymbols.length}{tl({ zh: " 个)", en: " selected)" })}</span>
          </span>
          <InfoHint content={INFO_HINTS.backtest.symbols} />
        </div>
        <div className="flex flex-wrap gap-2">
          <SelectAllResultsButton
            totalCount={totalCount}
            isPending={selectAllCandidates.isPending}
            onSelectAll={() => selectAllCandidates.mutate()}
          />
          {selectedSymbols.length > 0 && (
            <button onClick={clearSelection} className="text-xs text-muted-foreground hover:underline">
              {tl({ zh: "清空", en: "Clear" })}
            </button>
          )}
          <button onClick={() => setShowWatchlist((v) => !v)} className="text-xs text-primary hover:underline">
            {tl({ zh: "标的组", en: "Watchlists" })}
          </button>
        </div>
      </div>

      {/* Search + filter row */}
      <div className="mb-2 flex flex-wrap gap-2">
        <label className="flex min-w-0 grow basis-48 items-center gap-2">
          <span className="sr-only">{tl({ zh: "搜索代码/名称", en: "Search code or name" })}</span>
          <input
            placeholder={tl({ zh: "搜索代码/名称(至少2字符)...", en: "Search code or name (min 2 chars)..." })}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="min-w-0 flex-1 rounded-md border border-input bg-card px-3 py-1.5 text-sm text-foreground outline-none placeholder:text-muted-foreground focus-visible:ring-1 focus-visible:ring-ring"
          />
        </label>
        <label className="flex items-center gap-2">
          <span className="sr-only">{tl({ zh: "市场筛选", en: "Market filter" })}</span>
          <select value={marketFilter} onChange={(e) => setMarketFilter(e.target.value)} className="rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground">
            {MARKETS.map((m) => (<option key={m.value} value={m.value}>{tl(m.label)}</option>))}
          </select>
        </label>
        <label className="flex items-center gap-2">
          <span className="sr-only">{tl({ zh: "类型筛选", en: "Type filter" })}</span>
          <select value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)} className="rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground">
            {TYPES.map((t) => (<option key={t.value} value={t.value}>{tl(t.label)}</option>))}
          </select>
        </label>
      </div>

      {/* Candidate list */}
      <div className="max-h-48 overflow-y-auto border rounded bg-card">
        {candidates.length === 0 && (
          <p className="text-xs text-muted-foreground/70 p-3 text-center">
            {searchQuery.length >= 2 ? tl({ zh: "无匹配结果", en: "No matching results" }) : tl({ zh: "输入搜索或选择筛选条件", en: "Enter a search or pick a filter" })}
          </p>
        )}
        {candidates.map((c) => {
          const checked = selectedSymbols.includes(c.code);
          return (
            <label key={c.code} className="flex items-center gap-2 px-3 py-1.5 hover:bg-accent cursor-pointer text-sm">
              <input type="checkbox" checked={checked} onChange={() => toggleSymbol(c.code)} />
              <span className="font-mono text-xs">{c.code}</span>
              <span className="text-muted-foreground text-xs truncate">{c.name}</span>
            </label>
          );
        })}
      </div>

      {/* Pagination */}
      {totalCount > pageSize && (
        <div className="flex items-center justify-between mt-2 text-xs text-muted-foreground">
          <span>
            {tl({ zh: `第 ${rangeStart}-${rangeEnd} 条 / 共 ${totalCount} 条`, en: `${rangeStart}-${rangeEnd} of ${totalCount}` })}
            {selectedOnPage > 0 && <span className="ml-2 text-primary">{tl({ zh: `本页已选 ${selectedOnPage}`, en: `${selectedOnPage} selected on this page` })}</span>}
          </span>
          <div className="flex gap-1">
            <button
              onClick={() => onPageChange(page - 1)}
              disabled={page === 0}
              className="px-2 py-0.5 border rounded hover:bg-secondary disabled:opacity-30"
            >
              {tl({ zh: "上一页", en: "Prev" })}
            </button>
            <span className="px-1 py-0.5">{page + 1}/{totalPages}</span>
            <button
              onClick={() => onPageChange(page + 1)}
              disabled={page + 1 >= totalPages}
              className="px-2 py-0.5 border rounded hover:bg-secondary disabled:opacity-30"
            >
              {tl({ zh: "下一页", en: "Next" })}
            </button>
          </div>
        </div>
      )}
      {totalCount > 0 && totalCount <= pageSize && (
        <div className="mt-2 text-xs text-muted-foreground/70">{tl({ zh: `共 ${totalCount} 条`, en: `${totalCount} total` })}{selectedOnPage > 0 && tl({ zh: ` · 已选 ${selectedSymbols.length}`, en: ` · ${selectedSymbols.length} selected` })}</div>
      )}

      {/* Selected symbols summary */}
      {selectedSymbols.length > 0 && (
        <div className="mt-2">
          {selectedSymbols.length <= 50 ? (
            <div className="flex flex-wrap gap-1">
              {selectedSymbols.map((code) => (
                <span key={code} className="inline-flex items-center gap-1 rounded-md bg-primary/15 px-2 py-0.5 font-mono text-xs text-primary">
                  {code}
                  <button aria-label={tl({ zh: "移除 " + code, en: "Remove " + code })}
                    onClick={() => toggleSymbol(code)} className="px-1 py-1 text-primary">×</button>
                </span>
              ))}
            </div>
          ) : (
            <div className="text-xs text-muted-foreground">
              {tl({ zh: `已选 ${selectedSymbols.length} 个标的`, en: `${selectedSymbols.length} symbols selected` })}
              <button onClick={clearSelection} className="ml-2 text-destructive hover:underline">{tl({ zh: "清空", en: "Clear" })}</button>
            </div>
          )}
        </div>
      )}

      {/* Watchlist panel */}
      {showWatchlist && (
        <div className="mt-3 border-t pt-3 space-y-2">
          <div className="flex gap-1">
            <input
              placeholder={tl({ zh: "新标的组名称...", en: "New watchlist name..." })}
              value={newWlName}
              onChange={(e) => setNewWlName(e.target.value)}
              className="min-w-0 flex-1 border border-input bg-card text-foreground rounded px-2 py-1 text-sm placeholder:text-muted-foreground focus-visible:ring-1 focus-visible:ring-ring outline-none"
            />
            <button
              onClick={() => newWlName.trim() && createWl.mutate(newWlName.trim())}
              disabled={!newWlName.trim() || createWl.isPending}
              className="text-xs bg-primary text-primary-foreground rounded px-3 py-1 hover:bg-primary/90 disabled:opacity-50"
            >
              {tl({ zh: "存当前选择", en: "Save selection" })}
            </button>
          </div>
          {watchlists?.map((wl) => (
            <div key={wl.id} className="flex items-center justify-between text-sm bg-card border rounded px-2 py-1">
              <span className="truncate">
                {wl.name} <span className="text-muted-foreground/70">({wl.item_count})</span>
              </span>
              <div className="flex gap-2 shrink-0">
                <button onClick={() => loadWl.mutate(wl.id)} className="text-xs text-primary hover:underline">{tl({ zh: "载入", en: "Load" })}</button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ---- History card ----
function HistoryCard({
  item,
  active,
  loading,
  onClick,
  onDelete,
}: {
  item: BacktestHistoryItem;
  active: boolean;
  loading: boolean;
  onClick: () => void;
  onDelete: () => void;
}) {
  const { tl } = useT();
  const ret = item.metrics?.total_return;
  const tradeCount = item.metrics?.trade_count;
  const sharpe = item.metrics?.sharpe_ratio;
  const summaryParts: string[] = [];
  if (tradeCount !== undefined) {
    summaryParts.push(tl({ zh: `成交 ${tradeCount} 笔`, en: `${tradeCount} trades` }));
  }
  if (sharpe !== undefined) {
    summaryParts.push(tl({ zh: `夏普 ${sharpe.toFixed(2)}`, en: `Sharpe ${sharpe.toFixed(2)}` }));
  }
  return (
    <MasterListItem
      selected={active}
      onClick={() => {
        if (!loading) onClick();
      }}
    >
      <div className="flex items-start justify-between">
        <div className="min-w-0">
          <div className="text-xs font-mono text-muted-foreground truncate">#{item.id} · {item.strategy}</div>
          <div className="text-xs text-muted-foreground/70 mt-0.5">
            {tl({ zh: `${item.symbols.length} 标的 · ${item.start.slice(0, 10)} ~ ${item.end.slice(0, 10)}`, en: `${item.symbols.length} symbols · ${item.start.slice(0, 10)} ~ ${item.end.slice(0, 10)}` })}
          </div>
          {summaryParts.length > 0 && (
            <div className="mt-0.5 text-xs tabular-nums text-muted-foreground/70">
              {summaryParts.join(" · ")}
            </div>
          )}
          {ret !== undefined && (
            <div className={`text-sm font-bold mt-1 ${ret >= 0 ? "text-success" : "text-destructive"}`}>
              {(ret * 100).toFixed(2)}%
            </div>
          )}
        </div>
        <div className="flex flex-col items-end gap-1 shrink-0">
          <span
            className="text-xs tabular-nums text-muted-foreground"
            title={new Date(item.created_at).toLocaleString()}
          >
            {formatHistoryTime(item.created_at)}
          </span>
          <span
            role="button"
            tabIndex={0}
            onClick={(e) => {
              e.stopPropagation();
              onDelete();
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                e.stopPropagation();
                onDelete();
              }
            }}
            className="cursor-pointer text-xs text-muted-foreground hover:text-destructive"
          >
            {tl({ zh: "删除", en: "Delete" })}
          </span>
        </div>
      </div>
      {loading && <div className="text-xs text-primary mt-1">{tl({ zh: "加载中...", en: "Loading..." })}</div>}
    </MasterListItem>
  );
}

function MetricCard({
  label,
  value,
  positive,
}: {
  label: string;
  value: string;
  positive?: boolean;
}) {
  const color =
    positive === undefined ? "" : positive ? "text-success" : "text-destructive";
  return (
    <div className="min-w-0 break-words rounded-lg border border-border bg-card p-4">
      <div className="text-muted-foreground text-sm">{label}</div>
      <div className={`mt-1 break-all text-lg font-semibold tabular-nums sm:text-xl ${color}`}>{value}</div>
    </div>
  );
}
