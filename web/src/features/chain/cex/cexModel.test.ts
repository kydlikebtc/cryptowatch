import { describe, expect, it } from "vitest";

import { BATCH_STATUSES } from "../../../contract/index.ts";
import type { VenueBatches } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import {
  STATUS_TONE,
  baselineValueText,
  batchSizeText,
  consensusText,
  kindText,
  retainedText,
  statusDetail,
  tiltStoppedAt,
  venueEmptyText,
} from "./cexModel.ts";

const cex = blockFixture("cex_positions").payload;
const HOUR = 3_600_000;
const [binance, bybit, okx] = cex.batches as [VenueBatches, VenueBatches, VenueBatches];

describe("多空统计断更", () => {
  const NOW = 100 * HOUR;
  const at = (minutes: number, pctl: number | null = null) => ({ as_of_ms: NOW - minutes * 60_000, pctl });

  it("落后超过三个 5 分钟点才算停更；没有数据、还在门槛内的不标", () => {
    expect(tiltStoppedAt(at(15), NOW)).toBeNull();
    expect(tiltStoppedAt(at(16), NOW)).toBe(NOW - 16 * 60_000);
    expect(tiltStoppedAt({ as_of_ms: null, pctl: null }, NOW)).toBeNull();
  });

  it("服务端还给分位时不标：用小时粒度顶替的行允许更久", () => {
    expect(tiltStoppedAt(at(55, 62), NOW)).toBeNull();
  });
});

describe("批次文案", () => {
  it("规模写成「不少于」：它是下限", () => {
    expect(batchSizeText(binance.items[0]!)).toEqual({ btc: "不少于 3,120 BTC", usd: "≥ $306.7M" });
  });

  it("状态附带持续时间；已出清写明原因，不再计持续时间", () => {
    const held = binance.items[0]!;
    expect(statusDetail(held, held.status_since_ms + 14 * HOUR)).toBe("持续 14 小时");
    expect(statusDetail(bybit.items[1]!, 0)).toBe("止盈离场");
    expect(statusDetail({ ...bybit.items[1]!, cleared_reason: "stop" }, 0)).toBe("止损离场");
    expect(statusDetail({ ...bybit.items[1]!, cleared_reason: "flat" }, 0)).toBe("平出");
  });

  it("留存：算不出为「—」；退化算法要注明", () => {
    expect(retainedText(binance.items[0]!)).toEqual({ value: "62.4%", method: null });
    expect(retainedText({ ...binance.items[0]!, retained_method: "net_oi" }).method).toBe("按 OI 净变化");
    expect(retainedText(binance.items[2]!).value).toBe("—");
  });

  it("每个状态都有对应的色调", () => {
    for (const status of BATCH_STATUSES) expect(STATUS_TONE[status]).toBeDefined();
    expect(STATUS_TONE.stopping_out).toBe("bearish");
    expect(STATUS_TONE.taking_profit).toBe("bullish");
  });

  it("一所没有批次时说清是积累中、已停用还是确实没有", () => {
    expect(venueEmptyText(okx, null)).toBe("积累中：已有 218 个有效小时，历史够了才开始识别批次");
    expect(venueEmptyText({ ...okx, state: "disabled" }, "该场所已在配置里停用")).toBe("该场所已在配置里停用");
    expect(venueEmptyText({ ...okx, state: "disabled" }, null)).toBe("该场所已停用");
    expect(venueEmptyText({ ...bybit, items: [] }, null)).toBe("近期没有显著批次");
    expect(venueEmptyText(bybit, null)).toBeNull();
  });
});

describe("大户倾向文案", () => {
  it("OKX 的口径叫「精英」，与币安的「大户」不是一回事", () => {
    expect(kindText("binance", "top_position")).toBe("大户 · 持仓量");
    expect(kindText("okx", "top_position")).toBe("精英 · 持仓量");
    expect(kindText("okx", "top_account")).toBe("精英 · 账户数");
    expect(kindText("bybit", "all_account")).toBe("全体 · 账户数");
  });

  it("共识为 null 时不当成「没有共识」", () => {
    expect(consensusText("aligned_long")).toMatchObject({ label: "两所大户同步偏多", dir: 1 });
    expect(consensusText("aligned_short").dir).toBe(-1);
    expect(consensusText("split").label).toBe("两所分歧");
    expect(consensusText("neutral").label).toBe("没有明显共识");
    expect(consensusText(null)).toMatchObject({ label: "暂不判断", dir: null });
  });

  it("分位与 z：基线不足是「积累中」，场所停用是「—」", () => {
    expect(baselineValueText(1.357, false, (v) => v.toFixed(2))).toBe("1.36");
    expect(baselineValueText(null, false, String)).toBe("积累中");
    expect(baselineValueText(null, true, String)).toBe("—");
  });
});
