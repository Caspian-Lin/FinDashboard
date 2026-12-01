import { describe, expect, it } from "vitest";
import {
  dataHref,
  parseDataTab,
  RELEASE_KIND_DATASET,
} from "./data-links";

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
