import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import {
  autoPriceDomain,
  axisCols,
  colToMs,
  initialViewport,
  isDefaultViewport,
  msToCol,
  panPrice,
  panTime,
  pinPrice,
  presetPrice,
  priceDomain,
  rebaseViewport,
  revealCol,
  stretchPrice,
  windowOf,
  zoomTime,
} from "./viewport.ts";

const samples = blockFixture("panorama").payload.views;
/** 没有未收盘那一列的视图（刚跨过列边界，或旧快照）。 */
const views = samples.map((row) => ({ ...row, live_candle: null }));
const view = views[3]!;
const base = initialViewport(view);

describe("时间轴缩放", () => {
  it("锚点列在屏幕上的位置不动", () => {
    const next = zoomTime(base, 2, 30);
    expect(next.x1 - next.x0).toBe(24);
    expect((30 - next.x0) / 24).toBeCloseTo(30 / 48, 9);
  });

  it("至少保留 12 列，缩小不超过全部列", () => {
    const zoomed = zoomTime(base, 1_000, 10);
    expect(zoomed.x1 - zoomed.x0).toBe(12);
    expect(zoomTime(zoomed, 1.5, 10)).toBe(zoomed);
    const out = zoomTime(zoomed, 0.0001, 10);
    expect(windowOf(out)).toEqual({ lo: 0, hi: 48 });
    expect(isDefaultViewport(out)).toBe(true);
  });

  it("锚点在边缘时窗口不越界；非法倍数原样返回", () => {
    const right = zoomTime(base, 4, 48);
    expect(windowOf(right)).toEqual({ lo: 36, hi: 48 });
    expect(zoomTime(base, Number.NaN, 3)).toBe(base);
    expect(zoomTime(base, 0, 3)).toBe(base);
  });

  it("列数本来就少于下限时不缩放", () => {
    const few = initialViewport({ ...view, cols: 8 });
    expect(zoomTime(few, 3, 4)).toBe(few);
  });
});

describe("平移与光标可见", () => {
  const zoomed = zoomTime(base, 4, 24);

  it("到头就停，返回同一个对象（避免无谓重绘）", () => {
    const end = panTime(zoomed, 999);
    expect(windowOf(end)).toEqual({ lo: 36, hi: 48 });
    expect(panTime(end, 5)).toBe(end);
    expect(panTime(zoomed, -999).x0).toBe(0);
  });

  it("revealCol 只在需要时平移", () => {
    expect(revealCol(zoomed, 20)).toBe(zoomed);
    expect(revealCol(zoomed, 47).x1).toBe(48);
    expect(revealCol(zoomed, 2).x0).toBe(2);
  });
});

describe("价格轴", () => {
  it("自适应范围包住可见 K 线，并随窗口变化", () => {
    const all = autoPriceDomain(view, windowOf(base))!;
    const highs = view.candles.map((candle) => candle[2]);
    const lows = view.candles.map((candle) => candle[3]);
    expect(all.hi).toBeGreaterThan(Math.max(...highs));
    expect(all.lo).toBeLessThan(Math.min(...lows));
    const part = autoPriceDomain(view, { lo: 36, hi: 48 })!;
    expect(part.hi - part.lo).toBeLessThan(all.hi - all.lo);
  });

  it("波动很小时至少覆盖三个价格桶", () => {
    const calm = views[0]!;
    const domain = autoPriceDomain(calm, { lo: 0, hi: 60 })!;
    expect(domain.hi - domain.lo).toBeCloseTo(600, 6);
  });

  it("窗口里没有 K 线时退回整个视图；完全没有则为 null", () => {
    const holed = { ...view, candles: view.candles.slice(0, 10) };
    expect(autoPriceDomain(holed, { lo: 30, hi: 48 })).toEqual(autoPriceDomain(holed, { lo: 0, hi: 48 }));
    expect(autoPriceDomain({ ...view, candles: [] }, { lo: 0, hi: 48 })).toBeNull();
    expect(priceDomain(base, { ...view, candles: [] })).toBeNull();
  });

  it("拉伸以锚点价格为不动点，且有宽窄极限", () => {
    const current = { lo: 96_000, hi: 98_000 };
    const next = stretchPrice(base, current, 2, 97_500, 250).price!;
    expect(next).toEqual({ lo: 96_750, hi: 97_750 });
    const narrow = stretchPrice(base, current, 1e6, 97_000, 250).price!;
    expect(narrow.hi - narrow.lo).toBeCloseTo(125, 6);
    const wide = stretchPrice(base, current, 1e-6, 97_000, 250).price!;
    expect(wide.hi - wide.lo).toBeCloseTo(97_000 * 0.8, 3);
    expect(stretchPrice(base, current, Number.NaN, 97_000, 250)).toBe(base);
  });

  it("上下平移只在手动模式生效；预设以给定价为中心", () => {
    expect(panPrice(base, 100)).toBe(base);
    const manual = presetPrice(base, 100_000, 3);
    expect(manual.price).toEqual({ lo: 97_000, hi: 103_000 });
    expect(panPrice(manual, 500).price).toEqual({ lo: 97_500, hi: 103_500 });
    expect(panPrice(manual, 0)).toBe(manual);
    expect(panPrice(manual, -1e9).price!.lo).toBe(0);
    expect(priceDomain(manual, view)).toEqual(manual.price);
  });

  it("转手动时停在当前范围，画面不跳；已经是手动的不动", () => {
    const current = priceDomain(base, view)!;
    const pinned = pinPrice(base, current);
    expect(priceDomain(pinned, view)).toEqual(current);
    expect(pinPrice(pinned, { lo: 1, hi: 2 })).toBe(pinned);
  });

  it("最宽的预设再往里拉伸不会先跳一下", () => {
    const wide = presetPrice(base, 100_000, 35).price!;
    const next = stretchPrice(base, wide, 1.01, 100_000, 250).price!;
    expect(next.hi - next.lo).toBeCloseTo(70_000 / 1.01, 3);
  });
});

describe("新一轮数据到来", () => {
  const next = { ...view, start_ms: view.start_ms + 2 * view.col_ms };

  it("没有旧视口、换视图、换网格都复位", () => {
    expect(rebaseViewport(null, view)).toEqual(base);
    expect(rebaseViewport(zoomTime(base, 3, 9), views[0]!)).toEqual(initialViewport(views[0]!));
    expect(rebaseViewport(base, { ...view, cols: 60 }).cols).toBe(60);
  });

  it("起点没变时返回同一个对象", () => {
    expect(rebaseViewport(base, view)).toBe(base);
  });

  it("贴着最新一列的继续贴着", () => {
    const end = panTime(zoomTime(base, 4, 24), 999);
    expect(windowOf(rebaseViewport(end, next))).toEqual({ lo: 36, hi: 48 });
  });

  it("看历史的停在原来的时刻，移出范围则收回来", () => {
    const past = { ...base, x0: 10, x1: 22 };
    const moved = rebaseViewport(past, next);
    expect(windowOf(moved)).toEqual({ lo: 8, hi: 20 });
    expect(colToMs(moved.x0, next)).toBe(colToMs(past.x0, view));
    expect(windowOf(rebaseViewport({ ...base, x0: 1, x1: 13 }, next))).toEqual({ lo: 0, hi: 12 });
  });

  it("时刻与列互逆", () => {
    expect(msToCol(colToMs(7.5, view), view)).toBe(7.5);
  });
});

describe("未收盘的那一列", () => {
  const live = samples[3]!;
  const start = initialViewport(live);
  const next = { ...live, start_ms: live.start_ms + live.col_ms };

  it("有这一根时右边多一列，没有就不多", () => {
    expect([axisCols(live), axisCols(view), axisCols(samples[0]!)]).toEqual([49, 48, 60]);
    expect(windowOf(start)).toEqual({ lo: 0, hi: 49 });
    expect(isDefaultViewport(start)).toBe(true);
    expect(colToMs(48, live)).toBe(live.live_candle![0]);
  });

  it("自适应价格范围包住它；只看历史时不受它影响", () => {
    const spiky = { ...live, live_candle: [live.live_candle![0], 97_000, 120_000, 96_000, 97_000, 1] as [number, number, number, number, number, number] };
    expect(autoPriceDomain(spiky, windowOf(start))!.hi).toBeGreaterThan(120_000);
    expect(autoPriceDomain(spiky, { lo: 0, hi: 48 })!.hi).toBeLessThan(120_000);
    expect(autoPriceDomain({ ...spiky, candles: [] }, windowOf(start))).toBeNull();
  });

  it("跨过列边界：消失再出现，看全图的仍看全图，贴着右边的仍贴着，看历史的不动", () => {
    const gone = { ...next, live_candle: null };
    const back = { ...next, live_candle: live.live_candle };
    expect(windowOf(rebaseViewport(start, gone))).toEqual({ lo: 0, hi: 48 });
    expect(windowOf(rebaseViewport(rebaseViewport(start, gone), back))).toEqual({ lo: 0, hi: 49 });
    const manual = presetPrice(start, 97_000, 5);
    expect(rebaseViewport(manual, gone)).toMatchObject({ x0: 0, x1: 48, price: manual.price });

    const right = { ...start, x0: 37, x1: 49 };
    expect(windowOf(rebaseViewport(right, gone))).toEqual({ lo: 36, hi: 48 });
    expect(windowOf(rebaseViewport(rebaseViewport(right, gone), back))).toEqual({ lo: 37, hi: 49 });
    // 几乎看全图时，少一列也放得下
    expect(windowOf(rebaseViewport({ ...start, x0: 0.5, x1: 49 }, gone))).toEqual({ lo: 0, hi: 48 });

    const past = { ...start, x0: 10, x1: 22 };
    expect(windowOf(rebaseViewport(past, gone))).toEqual({ lo: 9, hi: 21 });
  });
});
