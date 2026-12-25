import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { calibrationText, cardNote, heatGap, liqEstMissing, liqEstText, oiGap, sourceNotes } from "./notes.ts";
import type { Overlays } from "./notes.ts";

const hl = blockFixture("hl_positions").payload;
const liqEst = blockFixture("liq_est").payload;
const cex = blockFixture("cex_positions").payload;
const block = blockFixture("panorama").payload;

function ok<T>(payload: T) {
  return { payload, status: "ready" as const, level: "fresh" as const };
}
const allOk = { ...cex, batches: cex.batches.map((venue) => ({ ...venue, state: "ok" as const, lots: cex.batches[0]!.lots })) };
const ALL: Overlays = {
  hl: ok(hl),
  liqEst: ok(liqEst),
  cex: ok(allOk),
  ladder: ok(blockFixture("ladder").payload),
  chainLadder: ok(blockFixture("chain_ladder").payload),
  range: ok(blockFixture("range").payload),
};
function issues(patch: Partial<Overlays>): Readonly<Record<string, string | null>> {
  return Object.fromEntries(sourceNotes({ ...ALL, ...patch }).map((note) => [note.id, note.issue]));
}

describe("叠加数据的状态", () => {
  it("全部正常时没有提示", () => {
    expect(Object.values(issues({})).every((issue) => issue === null)).toBe(true);
  });

  it("没拿到、出错、加载中、延迟、过期各有说法", () => {
    const none = { payload: null, level: null };
    expect(issues({ hl: { ...none, status: "no_data" } })["hl"]).toBe("暂无数据");
    expect(issues({ hl: { ...none, status: "error" } })["hl"]).toBe("加载失败");
    expect(issues({ hl: { ...none, status: "loading" } })["hl"]).toBe("加载中");
    expect(issues({ ladder: { ...ALL.ladder, level: "stale" } })["ladder"]).toBe("数据过期");
    expect(issues({ ladder: { ...ALL.ladder, level: "delayed" } })["ladder"]).toBe("数据延迟");
  });

  it("覆盖率不足、积累中时给出原因", () => {
    const census = { ...hl, liq_map: null, cost_bands: null, coverage: { ...hl.coverage, pct: 21.34 } };
    expect(issues({ hl: ok(census) })["hl"]).toBe("覆盖率不足（21.3%），清算地图与成本带暂缺");
    const unknown = { ...census, coverage: { ...hl.coverage, pct: null } };
    expect(issues({ hl: ok(unknown) })["hl"]).toBe("取不到全市场 OI，清算地图与成本带暂缺");
    const empty = { ...liqEst, profiles: liqEst.profiles.map((profile) => ({ ...profile, bins: [] })) };
    expect(issues({ liqEst: ok(empty) })["liqEst"]).toBe("积累中");
    expect(issues({ liqEst: ok({ ...empty, price: null }) })["liqEst"]).toBe("没有现价，暂不出图");
    const warming = { ...cex, batches: cex.batches.map((venue) => ({ ...venue, state: "warming" as const })) };
    expect(issues({ cex: ok(warming) })["cex"]).toBe("积累中");
  });

  it("CEX 批次按场所写：部分积累中、停用、断更都点名", () => {
    const states = (list: readonly ("ok" | "warming" | "disabled")[], unavailable = cex.unavailable) => ({
      ...allOk,
      unavailable,
      batches: allOk.batches.map((venue, index) => ({ ...venue, state: list[index]! })),
    });
    expect(issues({ cex: ok(states(["ok", "disabled", "warming"])) })["cex"]).toBe("Bybit 已停用、OKX 积累中");
    expect(issues({ cex: ok(states(["disabled", "disabled", "disabled"])) })["cex"]).toBe("已停用");
    const stale = [{ id: "venue_stale:bybit", title: "Bybit 数据断更", reason: "OI 停在 3 小时前" }];
    expect(issues({ cex: ok(states(["ok", "ok", "ok"], stale)) })["cex"]).toBe("Bybit 数据断更");
  });

  it("清算估算泳道只看当前选的那一档：另一档历史不够不影响它", () => {
    const profiles = liqEst.profiles.map((profile) => (profile.id === "major" ? { ...profile, bins: [], mmr: [] } : profile));
    const half = { ...liqEst, profiles };
    expect(liqEstMissing(half, "short")).toBeNull();
    expect(liqEstMissing(half, "major")).toBe("积累中");
    expect(liqEstMissing({ ...half, price: null }, "major")).toBe("没有现价");
    expect(liqEstMissing({ ...half, price: null, venues_used: [] }, "major")).toBe("积累中");
    const quiet = { ...liqEst, profiles: liqEst.profiles.map((profile) => ({ ...profile, bins: [] })) };
    expect(liqEstMissing(quiet, "major")).toBe("暂无估算带");
  });

  it("校准状态的文案", () => {
    expect(calibrationText(null)).toBe("未校准");
    expect(calibrationText(liqEst)).toBe("未校准");
    expect(liqEstText(liqEst)).toBe("只有相对强度，未校准");
    const calibrated = { ...liqEst, calibration: { ...liqEst.calibration, status: "calibrated" as const } };
    expect(liqEstText(calibrated)).toBe("相对强度与估算金额，已校准");
  });
});

describe("热图缺层的原因", () => {
  it("有数据或关闭时没有提示；缺层时各有原因", () => {
    const view = block.views[0]!;
    expect(heatGap(view, null)).toBeNull();
    expect(heatGap(view, "net")).toBeNull();
    expect(heatGap(view, "quad")).toContain("5 分钟");
    expect(heatGap({ ...view, big: null }, "big")).toContain("采集上线");
    expect(heatGap({ ...view, hl: null }, "hl")).toContain("HL");
    expect(heatGap({ ...view, net: null }, "net")).toContain("主动净量");
  });

  it("列宽够却没有 OI：说明是没凑齐数据，不归咎于列宽", () => {
    const [hour, , , day] = block.views;
    expect(oiGap(hour!)).toContain("列宽小于");
    expect(oiGap(day!)).toBe("这段时间没有凑齐三所 OI 数据（回补中或采集中断）");
    const gap = heatGap({ ...day!, quad: null }, "quad");
    expect(gap).toContain("没有凑齐三所 OI 数据");
    expect(gap).not.toContain("列宽");
  });
});

describe("卡片口径", () => {
  it("门槛、档位、采集起点、规则版本都取自数据", () => {
    const text = cardNote(block);
    for (const part of ["binance.perp", "binance.spot", "$1.0M", "$100K / $500K / $1.0M", "panorama-rules-v2", "不是真实持仓"]) {
      expect(text).toContain(part);
    }
    const bare = { ...block, views: block.views.map((view) => ({ ...view, hl: null, big: null, net: null })) };
    expect(cardNote(bare)).not.toContain("起），自");
    expect(cardNote(bare)).toContain("公开成交");
  });

  it("各层来自哪几家都写明：强平不含 OKX，四象限还用到币安的价格与主动买卖", () => {
    const text = cardNote(block);
    expect(text).toContain("强平额只含币安与 Bybit，不含 OKX");
    expect(text).toContain("四象限足迹由三所持仓量变化，配合币安的价格涨跌与主动买卖推断");
    expect(text).toContain("断线与停机期间的加仓没有计入");
  });
});
