import { describe, expect, it } from "vitest";
import { formatCoverage } from "./data-labels";
import { reviewState } from "./data-navigation";
import {
  dataHref,
  normalizeLookupCode,
  opportunityCutoff,
  opportunityWindow,
  parseDataTab,
  RELEASE_KIND_DATASET,
  validLookupCode,
  validLookupDate,
} from "./data-links";

describe("查标的与补数共用的输入口径", () => {
  it("仅规范化六位数字交易所后缀，拒绝非法参数", () => {
    expect(normalizeLookupCode(" 000001.sz ")).toBe("000001.SZ");
    expect(normalizeLookupCode("rb2301.SHF")).toBe("rb2301.SHF");
    expect(validLookupCode("SHSE.600000")).toBe(true);
    expect(validLookupCode("../../data")).toBe(false);
    expect(validLookupCode("x".repeat(65))).toBe(false);
    expect(validLookupDate("2024-02-29")).toBe(true);
    for (const raw of ["2025-02-29", "2026-02-30", "2026-01", "0000-01-01", "", "2024-01-01T00:00"]) {
      expect(validLookupDate(raw)).toBe(false);
    }
  });

  it("极小缺口和极少记录不会因百分比取整而消失", () => {
    expect(formatCoverage(0.999999)).toBe(">99.9%");
    expect(formatCoverage(0.999999, 2)).toBe(">99.99%");
    expect(formatCoverage(0.000001, 2)).toBe("<0.01%");
    expect(formatCoverage(0.000001)).toBe("<0.1%");
    expect(formatCoverage(0)).toBe("0.0%");
    expect(formatCoverage(1)).toBe("100.0%");
    expect(formatCoverage(null)).toBe("—");
    expect(formatCoverage(99)).toBe("—");
  });
});

describe("dataHref", () => {
  it("选股入口保留代码和共同观察日，不推断未提供或不合法的日期", () => {
    const href = dataHref({
      tab: "datasets", view: "instruments", opportunity: "screen",
      lookup: "600000.SH", lookupStart: "2026-09-30", lookupEnd: "2026-09-30",
    });
    expect(href).toBe("/data?tab=datasets&view=instruments&opportunity=screen&lookup=600000.SH&lookupStart=2026-09-30&lookupEnd=2026-09-30");
    const params = new URL(href, "https://local.invalid").searchParams;
    expect(opportunityWindow(params)).toEqual({ mode: "screen", day: "2026-09-30", historyYear: null });
    expect(opportunityCutoff(params)).toBe("2026-09-30T17:00:00+08:00");
    params.set("opportunity", "carry");
    expect(opportunityWindow(params)?.historyYear).toBe(2023);
    params.set("lookupEnd", "2026-09-31");
    expect(opportunityWindow(params)).toEqual({ mode: "carry", day: "", historyYear: null });
    expect(opportunityCutoff(params)).toBeUndefined();
    params.delete("lookupEnd");
    expect(opportunityWindow(params)?.day).toBe("");
    params.set("opportunity", "invalid");
    expect(opportunityWindow(params)).toBeNull();
  });

  it("复盘返回只允许本站选股路径和有限字段", () => {
    const opportunity = "/research/opportunities?";
    expect(reviewState({ opportunity, account: "D", budget: 50000, unwanted: 5 })).toEqual({ opportunity, account: "D", budget: 50000 });
    expect(reviewState({ opportunity, budget: 500001 })).toBeNull();
    for (const unsafe of ["//other.invalid", "/research/opportunities/../orders", "/research/opportunities?x=1#bad", "/data"]) {
      expect(reviewState({ opportunity: unsafe })).toBeNull();
    }
  });

  it("默认概览省略 tab 参数", () => {
    expect(dataHref({})).toBe("/data");
    expect(dataHref({ tab: "overview" })).toBe("/data");
  });

  it("按稳定顺序拼接参数并跳过空值", () => {
    expect(
      dataHref({ tab: "datasets", release: "DR-1", dataset: "bars", status: null, q: "" }),
    ).toBe("/data?tab=datasets&dataset=bars&release=DR-1");
  });

  it("保留 topic 预填与 offset", () => {
    expect(dataHref({ tab: "sync", topic: "RT-1" })).toBe("/data?tab=sync&topic=RT-1");
    expect(dataHref({ tab: "datasets", offset: 40 })).toBe("/data?tab=datasets&offset=40");
  });
});

describe("parseDataTab", () => {
  it("未知值回退概览", () => {
    expect(parseDataTab(null)).toBe("overview");
    expect(parseDataTab("bogus")).toBe("overview");
    expect(parseDataTab("tech")).toBe("tech");
  });
});

describe("RELEASE_KIND_DATASET(发布 kind → 目录 key)", () => {
  it("遗留 bars 发布 kind 收敛到 bars", () => {
    expect(RELEASE_KIND_DATASET.a_share_tushare).toBe("bars");
    expect(RELEASE_KIND_DATASET.multi_asset_mixed).toBe("bars");
    expect(RELEASE_KIND_DATASET.daily_metrics).toBe("daily_metrics");
  });
});
