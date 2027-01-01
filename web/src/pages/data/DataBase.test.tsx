import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { TooltipProvider } from "@/components/ui/tooltip";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CatalogEntry, CatalogRelease, CoverageReport, DatasetDetail, TopicCoverage } from "@/lib/data-catalog";
import DataBase from "./DataBase";

const catalogMock = vi.hoisted(() => ({
  list: vi.fn(),
  dataset: vi.fn(),
  coverage: vi.fn(),
  presence: vi.fn(),
  release: vi.fn(),
  releaseInstruments: vi.fn(),
  references: vi.fn(),
  calendar: vi.fn(),
  topicCoverage: vi.fn(),
}));

vi.mock("@/lib/data-catalog", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/data-catalog")>();
  return { ...actual, catalogApi: catalogMock };
});

vi.mock("@/components/data/ResearchDataOps", () => ({
  default: (props: { embedded?: boolean; sub?: string }) => (
    <div data-testid="legacy-ops">
      旧操作面板 embedded={String(props.embedded)} sub={props.sub ?? "bars"}
    </div>
  ),
}));

function makeRelease(partial: Partial<CatalogRelease> = {}): CatalogRelease {
  return {
    release_id: "DR-512",
    dataset_name: "test-release",
    source: "tushare",
    version: "v1",
    dataset_kind: "daily_metrics",
    schema_version: "v1",
    start_date: "2024-01-02",
    end_date: "2024-12-31",
    adjustment: "none",
    symbol_count: 2,
    row_count: 400,
    coverage_pct: 0.98,
    quality_status: "passed",
    published_at: "2026-11-01T08:00:00Z",
    release_checksum: "a".repeat(64),
    storage_uri: "data_releases/DR-512",
    capabilities: [{ key: "stock", missing_requirements: [] }],
    ...partial,
  };
}

function makeEntry(partial: Partial<CatalogEntry> & Pick<CatalogEntry, "key" | "title" | "title_en" | "status">): CatalogEntry {
  return {
    storage: "research_table",
    publishable: true,
    source: "tushare",
    release: null,
    batch: null,
    coverage_pct: 0.98,
    symbol_count: 2,
    row_count: 400,
    denominator: "发布 expected_sessions x 发布标的数",
    local_start: "2024-01-02",
    local_end: "2024-12-31",
    updated_at: "2026-11-01T08:00:00Z",
    cache_files: 0,
    cache_bytes: 0,
    warnings: [],
    ...partial,
  };
}

const entries: CatalogEntry[] = [
  makeEntry({
    key: "bars",
    title: "行情 bars",
    title_en: "Market bars",
    status: "usable",
    release: makeRelease({ release_id: "DR-BARS", dataset_kind: "bars", dataset_name: "mixed" }),
  }),
  makeEntry({
    key: "daily_metrics",
    title: "每日指标",
    title_en: "Daily metrics",
    status: "ingested_not_published",
    release: null,
    coverage_pct: null,
    warnings: ["尚无可用发布"],
  }),
  makeEntry({
    key: "financial_indicators",
    title: "财务指标",
    title_en: "Financial indicators",
    status: "blocked",
    release: null,
    coverage_pct: null,
    warnings: ["quality gate rejected"],
  }),
  makeEntry({
    key: "profiles",
    title: "标的档案",
    title_en: "Instrument profiles",
    status: "not_ingested",
    release: null,
    coverage_pct: null,
    publishable: false,
  }),
];

const coverage: CoverageReport = {
  dataset: "daily_metrics",
  denominator: "发布 expected_sessions x 发布标的数",
  release: null,
  batch: null,
  coverage_pct: 0.98,
  expected_sessions: 400,
  missing_sessions: 2,
  symbols_with_gaps: 1,
  missing_preview: [],
  warnings: [],
};

const detail: DatasetDetail = {
  entry: entries[1],
  fields: ["trade_date", "close"],
  unit_notes: ["市值/股本为原始股数与元;比率为小数比例"],
  pit_rule: "trade_date 17:00 Asia/Shanghai(T 日收盘后)",
  calendar_market: "SSE",
  adjustment: null,
  publishable: true,
  releases: [makeRelease()],
  batches: [
    {
      id: 7,
      dataset: "daily_metrics",
      source: "tushare",
      dataset_version: "daily_metrics:2024-01-02",
      status: "failed",
      quality_status: "rejected",
      expected_rows: 100,
      received_rows: 90,
      accepted_rows: 80,
      rejected_rows: 10,
      parameters: {},
      error_summary: "quality gate rejected",
      started_at: "2026-11-01T07:00:00Z",
      completed_at: "2026-11-01T07:05:00Z",
      published_at: null,
    },
  ],
  failures: [],
};

const topicCoverage: TopicCoverage = {
  topic_id: "RT-512",
  releases: [
    {
      release_id: "DR-512",
      dataset: "daily_metrics",
      dataset_name: "test-release",
      source: "tushare",
      version: "v1",
      start_date: "2024-01-02",
      end_date: "2024-12-31",
      published_at: "2026-11-01T08:00:00Z",
      quality_status: "passed",
      coverage_pct: 0.75,
      expected_sessions: 400,
      missing_sessions: 100,
      symbols_with_gaps: 2,
      denominator: "发布 expected_sessions x 发布标的数",
      warnings: [],
    },
  ],
  coverage: {
    release_count: 1,
    dataset_count: 1,
    min_coverage_pct: 0.75,
    missing_sessions: 100,
    symbols_with_gaps: 2,
    denominators: ["发布 expected_sessions x 发布标的数"],
    resolved_by: "refs",
    warnings: [],
  },
  gaps: [
    {
      release_id: "DR-512",
      dataset: "daily_metrics",
      reason: "coverage_gap",
      message: "2 个标的缺 100 个期望交易日",
      coverage_pct: 0.75,
      missing_sessions: 100,
      symbols_with_gaps: 2,
    },
  ],
  last_sync: "2026-11-01T08:00:00Z",
  next_step: "fix_gaps",
};

function renderPage(path: string, state?: Record<string, unknown>) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[state ? { pathname: "/data", search: new URL(path, "https://local.invalid").search, state } : path]}>
        <TooltipProvider>
          <DataBase />
        </TooltipProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  catalogMock.list.mockResolvedValue({ items: entries, total: entries.length, limit: 200, offset: 0, generated_at: "2026-11-09T00:00:00Z" });
  catalogMock.dataset.mockResolvedValue(detail);
  catalogMock.coverage.mockResolvedValue(coverage);
  catalogMock.release.mockResolvedValue(makeRelease());
  catalogMock.releaseInstruments.mockResolvedValue({ release_id: "DR-512", items: [], total: 0, limit: 20, offset: 0 });
  catalogMock.references.mockResolvedValue({ release_id: "DR-512", items: [] });
  catalogMock.topicCoverage.mockResolvedValue(topicCoverage);
});

describe("数据基座页面(#512)", () => {
  it("默认渲染概览四个区:状态卡、缺口摘要、最近发布、快捷入口", async () => {
    renderPage("/data");
    expect(await screen.findByRole("heading", { level: 1, name: "数据基座" })).toBeInTheDocument();
    const summary = await screen.findByLabelText("目录状态");
    expect(within(summary).getByText("可研究")).toBeInTheDocument();
    expect(within(summary).getByText("已同步 · 待发布")).toBeInTheDocument();
    expect(screen.getByText("全局缺口摘要")).toBeInTheDocument();
    expect(screen.getByText("最近发布")).toBeInTheDocument();
    expect(screen.getByText("快捷入口")).toBeInTheDocument();
    // 最近发布里的 bars 发布可直接点开
    expect(screen.getByText("DR-BARS")).toBeInTheDocument();
    expect(screen.getByText("发布窗口 2024-01-02 → 2024-12-31")).toBeInTheDocument();
    expect(screen.getByText(/发布于 2026/)).toBeInTheDocument();
    expect(screen.getByText("tushare · none")).toBeInTheDocument();
    // 四个一级 tab 都存在
    for (const label of ["概览", "数据集", "同步与发布", "技术详情"]) {
      expect(screen.getByRole("tab", { name: label })).toBeInTheDocument();
    }
  });

  it("键盘(ArrowRight)可切换一级 tab,焦点与 aria-selected 同步", async () => {
    renderPage("/data");
    const overview = await screen.findByRole("tab", { name: "概览" });
    overview.focus();
    fireEvent.keyDown(overview, { key: "ArrowRight", code: "ArrowRight" });
    await waitFor(() => expect(screen.getByRole("tab", { name: "数据集" })).toHaveAttribute("aria-selected", "true"));
    expect(screen.getByRole("tab", { name: "概览" })).toHaveAttribute("aria-selected", "false");
  });

  it("数据集列表按服务端参数过滤,详情按钮打开抽屉", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&status=blocked");
    await waitFor(() =>
      expect(catalogMock.list).toHaveBeenCalledWith(
        expect.objectContaining({ status: "blocked", limit: 20, offset: 0 }),
      ),
    );
    expect(await screen.findByText("财务指标")).toBeInTheDocument();
    // 表格窄屏横向滚动由 Table 容器与 min-w 提供
    const table = document.querySelector("table");
    expect(table?.className).toContain("min-w-[60rem]");
    // 页签条在窄屏可横向滚动,不折行(主 tablist 为第一个;数据集内还有视图切换)
    expect(screen.getAllByRole("tablist")[0].className).toContain("overflow-x-auto");

    await user.click(screen.getByRole("button", { name: /查看 财务指标 详情/ }));
    expect(await screen.findByText("覆盖与缺口")).toBeInTheDocument();
    expect(await screen.findByText("trade_date 17:00 Asia/Shanghai(T 日收盘后)")).toBeInTheDocument();
    expect(screen.getByText("最近同步批次")).toBeInTheDocument();
  });

  it("从数据集打开历史发布只保留一个抽屉", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&topic=RT-home&fromRun=RR-home");
    await user.click(await screen.findByRole("button", { name: /查看 每日指标 详情/ }));
    await user.click(await screen.findByRole("button", { name: "查看发布" }));
    await screen.findByText("暂无引用");
    expect(screen.getAllByRole("dialog", { hidden: true })).toHaveLength(1);
  });

  it("数据集详情转技术详情仍能返回课题和运行", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&topic=RT-home&fromRun=RR-home");
    await user.click(await screen.findByRole("button", { name: /查看 每日指标 详情/ }));
    await user.click(await within(await screen.findByRole("dialog")).findByText("技术详情"));
    expect(await screen.findByRole("link", { name: /返回课题 RT-home/ })).toHaveAttribute("href", "/research/topics?topic=RT-home&section=data");
    expect(screen.getByRole("link", { name: /返回运行报告 RR-home/ })).toHaveAttribute("href", "/research/runs?run=RR-home&tab=report&topic=RT-home");
  });

  it("数据集和发布深链打开指定数据集及发布详情", async () => {
    renderPage("/data?tab=datasets&dataset=daily_metrics&release=DR-512");
    await waitFor(() =>
      expect(catalogMock.list).toHaveBeenCalledWith(
        expect.objectContaining({ dataset: "daily_metrics" }),
      ),
    );
    expect(await screen.findByText("DR-512")).toBeInTheDocument();
    // 发布详情里的引用区:空引用状态 + 限权说明
    expect(await screen.findByText("暂无引用")).toBeInTheDocument();
    expect(screen.getByText(/限权分页/)).toBeInTheDocument();
  });

  it("发布详情「技术详情」按钮跳到技术详情 tab 并关闭抽屉", async () => {
    renderPage("/data?tab=datasets&dataset=daily_metrics&release=DR-512&topic=RT-home&fromRun=RR-home");
    await screen.findByText("DR-512");
    const dialog = await screen.findByRole("dialog");
    const user = userEvent.setup();
    await user.click(within(dialog).getByText("技术详情"));
    const selected = document.querySelector('[role="tab"][aria-selected="true"]');
    expect(selected?.textContent).toContain("技术详情");
    // 抽屉依赖 ?release= 打开;跳转不再带 release,应已关闭。
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("link", { name: /返回课题 RT-home/ })).toHaveAttribute("href", "/research/topics?topic=RT-home&section=data");
    expect(screen.getByRole("link", { name: /返回运行报告 RR-home/ })).toHaveAttribute("href", "/research/runs?run=RR-home&tab=report&topic=RT-home");
  });

  it("退役的数据 tab 名称回到概览", async () => {
    renderPage("/data?tab=metrics");
    expect(await screen.findByRole("tab", { name: "概览", selected: true })).toBeInTheDocument();
  });

  it("新式 ?release= 深链缺 tab 时落数据集 tab 并推断 dataset", async () => {
    renderPage("/data?release=DR-512");
    await waitFor(() =>
      expect(catalogMock.list).toHaveBeenCalledWith(
        expect.objectContaining({ dataset: "daily_metrics" }),
      ),
    );
    // 抽屉打开时页面主体被 aria-hidden,直接读 DOM 的选中态。
    const selected = document.querySelector('[role="tab"][aria-selected="true"]');
    expect(selected?.textContent).toContain("数据集");
  });

  it("空目录显示空状态,不渲染表格", async () => {
    catalogMock.list.mockResolvedValue({ items: [], total: 0, limit: 200, offset: 0, generated_at: "2026-11-09T00:00:00Z" });
    renderPage("/data?tab=datasets");
    expect(await screen.findByText("没有匹配的数据集")).toBeInTheDocument();
    expect(document.querySelector("table")).toBeNull();
  });

  it("目录接口失败显示错误与重试,重试再次请求", async () => {
    const user = userEvent.setup();
    catalogMock.list.mockRejectedValueOnce(new Error("catalog down")).mockResolvedValue({
      items: entries,
      total: entries.length,
      limit: 200,
      offset: 0,
      generated_at: "2026-11-09T00:00:00Z",
    });
    renderPage("/data");
    expect(await screen.findByText("catalog down")).toBeInTheDocument();
    const calls = catalogMock.list.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(catalogMock.list.mock.calls.length).toBeGreaterThan(calls));
    expect(await screen.findByText("全局缺口摘要")).toBeInTheDocument();
  });

  it("同步与发布保留已有入口，空补数计划禁用", async () => {
    const user = userEvent.setup();
    renderPage("/data");
    await user.click(await screen.findByRole("tab", { name: "同步与发布" }));
    expect(await screen.findByText("同步与补数")).toBeInTheDocument();
    expect(screen.getByText("共享数据补数")).toBeInTheDocument();
    const pending = screen.getByRole("button", { name: "范围预检" });
    expect(pending).toBeDisabled();
    expect(screen.getByRole("button", { name: "确认提交补数请求" })).toBeDisabled();
    // 既有入口链接可达(行情拉取与发布向导)
    expect(screen.getByRole("link", { name: /行情拉取与发布向导/ })).toHaveAttribute(
      "href",
      "/data?tab=datasets&view=ops&sub=bars",
    );
  });

  it("同步与发布:首加载显示加载态,不渲染「全部可研究」健康文案", async () => {
    let resolveList: (value: unknown) => void = () => {};
    catalogMock.list.mockReturnValue(new Promise((resolve) => { resolveList = resolve; }));
    renderPage("/data?tab=sync");
    await waitFor(() => expect(document.querySelectorAll(".animate-pulse").length).toBeGreaterThan(0));
    expect(screen.queryByText("全部数据集均处于可研究状态。")).toBeNull();
    // 收尾:让挂起请求落地,避免测试环境卸载时等待未决 query。
    resolveList({ items: entries, total: entries.length, limit: 200, offset: 0, generated_at: "2026-11-09T00:00:00Z" });
    await waitFor(() => expect(document.querySelectorAll(".animate-pulse").length).toBe(0));
  });

  it("同步与发布:目录失败显示错误与重试,不渲染健康文案", async () => {
    const user = userEvent.setup();
    catalogMock.list.mockRejectedValue(new Error("sync status down"));
    renderPage("/data?tab=sync");
    expect(await screen.findByText("sync status down")).toBeInTheDocument();
    expect(screen.queryByText("全部数据集均处于可研究状态。")).toBeNull();
    const calls = catalogMock.list.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(catalogMock.list.mock.calls.length).toBeGreaterThan(calls));
  });

  it("顶部刷新重取数据集列表(不只刷概览)", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets");
    await waitFor(() =>
      expect(catalogMock.list).toHaveBeenCalledWith(expect.objectContaining({ limit: 20 })),
    );
    const pageCalls = () =>
      catalogMock.list.mock.calls.filter(([args]) => (args as { limit?: number })?.limit === 20).length;
    const before = pageCalls();
    await user.click(screen.getByRole("button", { name: "刷新目录" }));
    await waitFor(() => expect(pageCalls()).toBeGreaterThan(before));
  });

  it("顶部刷新重取技术详情的独立查询", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=tech");
    await waitFor(() => expect(catalogMock.dataset).toHaveBeenCalled());
    const before = catalogMock.dataset.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "刷新目录" }));
    await waitFor(() => expect(catalogMock.dataset.mock.calls.length).toBeGreaterThan(before));
  });

  it("数据集 tab 可切到旧操作面板子视图并保持 sub 参数", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&view=ops&sub=metrics");
    const legacy = await screen.findByTestId("legacy-ops");
    expect(legacy).toHaveTextContent("embedded=true");
    expect(legacy).toHaveTextContent("sub=metrics");
    await user.click(screen.getByRole("tab", { name: "数据目录" }));
    expect(await screen.findByText("筛选")).toBeInTheDocument();
  });

  it("技术详情展示质量/分区/批次/manifest 与任务日志入口", async () => {
    const user = userEvent.setup();
    renderPage("/data");
    await user.click(await screen.findByRole("tab", { name: "技术详情" }));
    expect(await screen.findByText("质量与状态")).toBeInTheDocument();
    expect(screen.getByText("分区与口径")).toBeInTheDocument();
    expect(screen.getAllByText("批次").length).toBeGreaterThan(0);
    expect(screen.getByText("Manifest 入口")).toBeInTheDocument();
    expect(screen.getByText("trade_date 17:00 Asia/Shanghai(T 日收盘后)")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /同步任务日志/ })[0]).toHaveAttribute(
      "href",
      "/jobs?kind=dataset_sync",
    );
    // 批次表展示失败批次的质量状态
    expect(screen.getAllByText("rejected").length).toBeGreaterThan(0);
  });

  it("课题数据视图:?topic= 命中发布集合与缺口", async () => {
    renderPage("/data?topic=RT-512");
    expect(await screen.findByText("课题数据范围")).toBeInTheDocument();
    expect(await screen.findByText(/1 份发布 · 1 个数据集/)).toBeInTheDocument();
    expect(screen.getByText("覆盖缺口")).toBeInTheDocument();
    expect(screen.getByText("有覆盖缺口,建议补数")).toBeInTheDocument();
    expect(catalogMock.topicCoverage).toHaveBeenCalledWith("RT-512");
  });

  it("课题数据视图:无引用显示空状态与范围预检链接", async () => {
    catalogMock.topicCoverage.mockResolvedValue({
      ...topicCoverage,
      topic_id: "RT-empty",
      releases: [],
      gaps: [],
      coverage: { ...topicCoverage.coverage, release_count: 0, dataset_count: 0, min_coverage_pct: null, missing_sessions: 0, symbols_with_gaps: 0, denominators: [] },
      last_sync: null,
      next_step: "no_refs",
    });
    renderPage("/data?topic=RT-empty");
    expect(await screen.findByText("本课题还没有引用数据发布")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "从本课题发起范围预检" })).toHaveAttribute(
      "href",
      "/data?tab=sync&topic=RT-empty",
    );
  });

  it("不把其他课题或不完整的覆盖记录当成当前课题", async () => {
    catalogMock.topicCoverage.mockResolvedValue(topicCoverage);
    renderPage("/data?topic=RT-other");
    expect(await screen.findByText("无法核对本课题的数据范围")).toBeInTheDocument();
    expect(screen.queryByText("本课题还没有引用数据发布")).toBeNull();
  });

  it("课题数据视图:接口失败显示错误与重试", async () => {
    catalogMock.topicCoverage.mockRejectedValue(new Error("topic coverage down"));
    renderPage("/data?topic=RT-512");
    expect(await screen.findByText("topic coverage down")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重试" })).toBeInTheDocument();
  });

  it("目录不可用时仍可核对指定课题，缺口链接固定原始发布及运行", async () => {
    catalogMock.list.mockRejectedValueOnce(new Error("catalog unavailable"));
    renderPage("/data?topic=RT-512&fromRun=RR-42");
    expect(await screen.findByText("catalog unavailable")).toBeVisible();
    expect(await screen.findByRole("link", { name: "定位缺失标的" })).toHaveAttribute(
      "href", "/data?tab=datasets&dataset=daily_metrics&release=DR-512&topic=RT-512&fromRun=RR-42&missing=1",
    );
    expect(screen.getByRole("link", { name: "预检补数范围" })).toHaveAttribute(
      "href", "/data?tab=sync&topic=RT-512&fromRun=RR-42",
    );
  });

  it("只有失效引用时引导核验轮次，不把断链当作待采购或待补数", async () => {
    catalogMock.topicCoverage.mockResolvedValueOnce({
      ...topicCoverage, releases: [], next_step: "blocked",
      gaps: [{ ...topicCoverage.gaps[0], reason: "release_not_found", message: "not found" }],
    });
    renderPage("/data?topic=RT-512");
    expect(await screen.findByRole("link", { name: "核对轮次引用" })).toHaveAttribute(
      "href", "/research/topics?topic=RT-512&section=timeline",
    );
    expect(screen.queryByRole("link", { name: "预检补数范围" })).toBeNull();
    expect(screen.queryByRole("link", { name: "定位缺失标的" })).toBeNull();
  });

  it("缺失数筛选、标的搜索与翻页独立于目录筛选，空页可以回到首页", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&release=DR-512&missing=1&releaseQ=600001&releaseOffset=20&q=bars");
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByRole("checkbox", { name: "仅看缺口" })).toBeChecked();
    expect(within(dialog).getByRole("searchbox", { name: "搜索发布标的" })).toHaveValue("600001");
    expect(catalogMock.releaseInstruments).toHaveBeenCalledWith(
      "DR-512", { missing_only: true, q: "600001", limit: 20, offset: 20 },
    );
    await user.click(within(dialog).getByRole("button", { name: "返回标的首页" }));
    await waitFor(() => expect(catalogMock.releaseInstruments).toHaveBeenLastCalledWith(
      "DR-512", { missing_only: true, q: "600001", limit: 20, offset: 0 },
    ));
    await user.click(within(dialog).getByRole("button", { name: "清除标的筛选" }));
    await waitFor(() => expect(catalogMock.releaseInstruments).toHaveBeenLastCalledWith(
      "DR-512", { missing_only: undefined, q: undefined, limit: 20, offset: 0 },
    ));
    await user.click(within(dialog).getByRole("button", { name: "关闭" }));
    expect(await screen.findByLabelText("关键词")).toHaveValue("bars");
  });

  it("标的反查拒绝非法代码、日期和倒序区间，不发请求", async () => {
    const user = userEvent.setup();
    renderPage("/data?tab=datasets&view=instruments&lookup=600001.SH&lookupStart=2024-02-30");
    expect(await screen.findByRole("alert")).toHaveTextContent("检查日期");
    const code = screen.getByLabelText("完整标的代码");
    await user.clear(code);
    await user.type(code, "bad/code");
    await user.click(screen.getByRole("button", { name: "查找发布" }));
    expect(screen.getByRole("alert")).toHaveTextContent("完整的标的代码");
    await user.clear(code);
    await user.type(code, "600001.sh");
    fireEvent.change(screen.getByLabelText("开始日期（可选）"), { target: { value: "2025-01-01" } });
    fireEvent.change(screen.getByLabelText("结束日期（可选）"), { target: { value: "2024-01-01" } });
    await user.click(screen.getByRole("button", { name: "查找发布" }));
    expect(screen.getByRole("alert")).toHaveTextContent("检查日期");
    expect(catalogMock.presence).not.toHaveBeenCalled();
  });

  it("按代码反查只发送指定范围。保留索引警告、空态及重试路径", async () => {
    const user = userEvent.setup();
    catalogMock.presence.mockRejectedValueOnce(new Error("index down"))
      .mockResolvedValueOnce({ code: "600001.SH", items: [], total: 0, warnings: ["partial index"] })
      .mockResolvedValueOnce({
        code: "600001.SH", total: 1, warnings: [],
        items: [{ ...makeRelease(), ready: false }],
      });
    renderPage("/data?tab=datasets&view=instruments&lookup=600001.sh&lookupStart=2025-01-01&lookupOffset=-3&topic=RT-512");
    expect(await screen.findByText("index down")).toBeVisible();
    expect(catalogMock.presence).toHaveBeenCalledWith(
      "600001.SH", { start: "2025-01-01", end: undefined, offset: 0, limit: 10 }, expect.any(AbortSignal),
    );
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText(/查询结果可能不完整/)).toBeVisible();
    expect(screen.getByRole("link", { name: "带入补数搜索" })).toHaveAttribute(
      "href", "/data?tab=sync&topic=RT-512&lookup=600001.SH&lookupStart=2025-01-01",
    );
    await user.click(screen.getByRole("button", { name: "不限日期重查" }));
    expect(await screen.findByText("标的未就绪")).toBeVisible();
    const href = screen.getByRole("link", { name: /查看缺项/ }).getAttribute("href")!;
    const params = new URL(href, "https://local.invalid").searchParams;
    expect(params.get("topic")).toBe("RT-512");
    expect(params.get("releaseQ")).toBe("600001.SH");
    expect(params.has("symbol")).toBe(false);
    expect(params.has("lookupStart")).toBe(false);
    expect(catalogMock.presence).toHaveBeenCalledTimes(3);
  });

  it("选股查询区分通用目录和规则 C，查同一行情发布内的基准后保留复盘来源", async () => {
    const user = userEvent.setup();
    catalogMock.presence.mockResolvedValue({ code: "600000.SH", warnings: [], total: 1, items: [
      { ...makeRelease({ release_id: "DR-other", end_date: "2026-09-30" }), ready: true },
    ] });
    catalogMock.release.mockResolvedValue(entries[0].release);
    const opportunity = "/research/opportunities?mode=study&symbols=600000.SH&date=2026-09-30&sessions=20";
    renderPage("/data?tab=datasets&view=instruments&opportunity=screen&lookup=600000.SH&lookupStart=2026-09-30&lookupEnd=2026-09-30",
      { opportunity, budget: 10000, account: "D" });
    expect(await screen.findByText("不含观察日")).toBeInTheDocument();
    expect(screen.getByText(/至少要有 21 个交易日/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "股票日频执行约束" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "股票公司行动" })).toBeNull();
    expect(screen.queryByRole("link", { name: "带入补数搜索" })).toBeNull();
    const sample = await screen.findByRole("link", { name: /核对样例/ });
    const target = new URL(sample.getAttribute("href")!, "https://local.invalid");
    expect(target.searchParams.get("as_of")).toBe("2026-09-30T17:00:00+08:00");
    expect(target.searchParams.get("symbol")).toBe("600000.SH");
    await user.click(screen.getByRole("link", { name: "在此发布查 000300.SH" }));
    await waitFor(() => expect(catalogMock.releaseInstruments).toHaveBeenCalledWith("DR-BARS",
      expect.objectContaining({ q: "000300.SH" })));
    expect(within(screen.getByRole("dialog")).getByRole("link", { name: "返回原复盘" })).toHaveAttribute("href", opportunity);
    await user.keyboard("{Escape}");
    expect(await screen.findByRole("link", { name: "返回原复盘" })).toHaveAttribute("href", opportunity);
    expect(screen.getByLabelText("完整标的代码")).toHaveValue("600000.SH");
  });

  it("方案 D 无输入代码仍提示三年历史、121 日和来源问题，查询链接不能伪造返回路径", async () => {
    catalogMock.list.mockResolvedValue({ items: [
      { ...entries[0], release: makeRelease({ dataset_kind: "bars", adjustment: "qfq" }) },
      { key: "corporate_actions", release: makeRelease({ dataset_kind: "corporate_actions", source: "mixed" }) },
    ], total: 2 });
    renderPage("/data?tab=datasets&view=instruments&opportunity=carry&lookupEnd=2024-02-27&returnTo=https://other.invalid",
      { opportunity: "//other.invalid" });
    expect(await screen.findByText(/复权口径不符/)).toBeInTheDocument();
    expect(screen.getByText(/2021–2023 年.*121/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "股票公司行动" })).toBeInTheDocument();
    expect(screen.getByText("历史起点过晚")).toBeInTheDocument();
    expect(screen.queryByText(/来源不符/)).toBeNull();
    expect(screen.queryByRole("link", { name: "返回原复盘" })).toBeNull();
    expect(screen.getByRole("link", { name: "核对并导入发布包" })).toHaveAttribute("href", expect.stringMatching(/opportunity=carry.*#release-bundles/));
    expect(catalogMock.presence).not.toHaveBeenCalled();
  });

  it("没有数据集时明确说明不可判定，避免误报全部可研究", async () => {
    catalogMock.list.mockResolvedValueOnce({ items: [], total: 0 });
    renderPage("/data?tab=sync");
    expect(await screen.findByText(/暂无可核对的同步状态/)).toBeVisible();
    expect(screen.queryByText("全部数据集均处于可研究状态。")).toBeNull();
  });
});
