import { describe, expect, it } from "vitest";
import { formatCoverage } from "./data-labels";
import {
  dataHref,
  normalizeLookupCode,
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
