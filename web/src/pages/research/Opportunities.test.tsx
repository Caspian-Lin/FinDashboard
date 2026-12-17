import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { completedRanking, parseStocks, requestFrom, targetPrice } from "@/lib/opportunities";
import { scanBatch } from "@/test/single-report";
import Opportunities from "./Opportunities";

afterEach(() => vi.unstubAllGlobals());

function show(path: string) {
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={[path]}><Opportunities /></MemoryRouter>
  </QueryClientProvider>);
}

it("清理代码、向上取整到分，预算不从网址读取", () => {
  expect(parseStocks("000001，600000.sh 000001.SZ")).toEqual(["000001.SZ", "600000.SH"]);
  expect(targetPrice(10.01, 5)).toBe(10.52);
  expect(requestFrom(new URLSearchParams("mode=study&symbols=000001&budget=99999"), 5000)).toMatchObject({ budget: 5000, sessions: 10, symbols: ["000001.SZ"] });
});

it("从筛选链接查看条件，翻页锁定三份发布、日期和自定义方案", async () => {
  const fetchPage = vi.fn(async (_path: string, options: RequestInit) => {
    const arg = JSON.parse(String(options.body));
    return Response.json({
      rows: [], missing: [], total: 160, scanned: 80, next_offset: arg.offset === 0 ? 80 : null,
      as_of: "2024-02-05", start: "2022-01-04", age_days: 170, quality: ["warnings"],
      releases: ["bars", "metrics", "limits"], plan: arg,
    });
  });
  vi.stubGlobal("fetch", fetchPage);
  show("/research/opportunities?mode=scan&target=8&sessions=5");
  expect(await screen.findByText(/尚未覆盖全市场/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "下一批" }));
  expect(await screen.findByText(/本次未找到符合条件的股票/)).toBeInTheDocument();
  expect(JSON.parse(String(fetchPage.mock.calls[1][1].body))).toMatchObject({
    mode: "scan", offset: 80, as_of: "2024-02-05", target: 8, sessions: 5, releases: ["bars", "metrics", "limits"],
  });
});

it("排名需从首批衔接到末批，锁定发布且核对全部匹配数量和股票", () => {
  const [a, b] = [scanBatch(0), scanBatch(1)];
  const scan = requestFrom(new URLSearchParams("mode=scan"), 5000)!;
  expect(completedRanking(scan, [a, b])?.top[0].symbol).toBe("600010.SH");
  expect(completedRanking({ ...scan, offset: 1 }, [a, b])).toBeUndefined();
  expect(completedRanking({ ...scan, mode: "study" }, [a, b])).toBeUndefined();
  expect(completedRanking(scan, [a])).toBeUndefined();
  expect(completedRanking(scan, [{ ...a, next_offset: 2 }, b])).toBeUndefined();
  expect(completedRanking(scan, [a, { ...b, releases: ["other"] }])).toBeUndefined();
  expect(completedRanking(scan, [a, { ...b, rows: a.rows }])).toBeUndefined();
  expect(completedRanking(scan, [a, { ...b, ranking: { ...b.ranking!, complete: false } }])).toBeUndefined();
  expect(completedRanking(scan, [a, { ...b, ranking: { ...b.ranking!, matched: 3 } }])).toBeUndefined();
});

it("从末批链接进入时仅可浏览代码，不标首位", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(scanBatch(1))));
  show("/research/opportunities?mode=scan&offset=1");
  expect(await screen.findByText(/无法核对完整排名/)).toBeInTheDocument();
  expect(screen.queryByText(/本次扫描首位/)).not.toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "候选股得分明细" })).not.toBeInTheDocument();
});

it("数据不足时给出下一步，不显示伪造的胜率", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: "opportunity_release_missing" }, { status: 404 })));
  show("/research/opportunities?mode=study&symbols=600000");
  expect(await screen.findByRole("alert")).toHaveTextContent("本机缺少");
  expect(screen.getByRole("link", { name: "查看数据" })).toHaveAttribute("href", "/data?tab=datasets");
  expect(screen.queryByText("0.00%")).not.toBeInTheDocument();
});
