import { describe, expect, it } from "vitest";

import type { PriceTick } from "../../contract/index.ts";
import { addAlert, checkTarget, clearFired, fireCrossed, markSeen, newlyFired, parseTarget } from "./priceAlertModel.ts";
import type { PriceAlert } from "./priceAlertModel.ts";

const T0 = 1_797_674_400_000;
const GAP_MS = 10_000;
/** 价格从成交到页面看见它，路上花的时间。 */
const LAG_MS = 400;
const LIMITS = { max: 3, maxRatio: 10 };

const tick = (price: number, atS = 1): PriceTick => ({ symbol: "BTC", price, ts_ms: T0 + atS * 1000 });
const START = tick(97_400, 0);

function alertAt(target: number, patch: Partial<PriceAlert> = {}): PriceAlert {
  return { id: `a${target}`, target, side: target > START.price ? "up" : "down", note: null, setMs: T0, fired: null, ...patch };
}
const firedAt = (target: number, atS = 1): PriceAlert =>
  alertAt(target, { fired: { ms: T0 + atS * 1000, foundMs: T0 + atS * 1000, price: target, found: { kind: "live" }, seen: false } });

/** 依次喂价格，返回每一步触发了哪些价位。 */
function run(alerts: readonly PriceAlert[], ticks: readonly PriceTick[], first: PriceTick | null = START) {
  let state = alerts;
  let prev = first;
  const steps = ticks.map((next) => {
    const after = fireCrossed(state, { prev, tick: next, maxGapMs: GAP_MS, nowMs: next.ts_ms + LAG_MS });
    const fired = newlyFired(state, after).map((alert) => alert.target);
    state = after;
    prev = next;
    return fired;
  });
  return { steps, state };
}

describe("到价判断", () => {
  it("上穿与下穿各在到达或越过的那一条价格触发", () => {
    const { steps } = run([alertAt(97_500), alertAt(97_000)], [tick(97_499.9), tick(97_500, 2), tick(97_200, 3), tick(96_990, 4)]);
    expect(steps).toEqual([[], [97_500], [], [97_000]]);
  });

  it("只触发一次：来回穿过也不再触发，并记下当时的时刻与价格", () => {
    const { steps, state } = run([alertAt(97_500)], [tick(97_512.3), tick(97_400, 2), tick(97_600, 3)]);
    expect(steps).toEqual([[97_500], [], []]);
    expect(state[0]?.fired).toEqual({
      ms: T0 + 1000,
      foundMs: T0 + 1000 + LAG_MS,
      price: 97_512.3,
      found: { kind: "live" },
      seen: false,
    });
  });

  it("一条价格跳过好几个价位：全部触发", () => {
    const { steps } = run([alertAt(97_500), alertAt(98_000), alertAt(99_000)], [tick(98_200)]);
    expect(steps).toEqual([[97_500, 98_000]]);
  });

  it("没有触发时原样返回同一份，不引起多余的保存", () => {
    const alerts = [alertAt(98_000), firedAt(97_500)];
    const step = { prev: START, tick: tick(97_900), maxGapMs: GAP_MS, nowMs: T0 + 1000 };
    expect(fireCrossed(alerts, step)).toBe(alerts);
  });

  it("设提醒之前的价格不算（别的标签页可能还停在旧价上）", () => {
    const alert = alertAt(97_500, { setMs: T0 + 5000 });
    expect(run([alert], [tick(97_600, 4), tick(97_600, 5), tick(97_600, 6)]).steps).toEqual([[], [], [97_500]]);
  });

  it("断线重连后的第一个价格已经越过：触发，并注明中断了多久", () => {
    const { state } = run([alertAt(97_500)], [tick(97_450), tick(98_000, 181)]);
    expect(state[0]?.fired).toMatchObject({ price: 98_000, found: { kind: "gap", gapMs: 180_000 } });
  });

  it("间隔没超过限度算一直连着；断线后没越过就继续等", () => {
    const edge = run([alertAt(97_500)], [tick(97_600, GAP_MS / 1000)]);
    expect(edge.state[0]?.fired?.found).toEqual({ kind: "live" });
    const waiting = run([alertAt(97_500)], [tick(97_450, 300), tick(97_600, 301)]);
    expect(waiting.steps).toEqual([[], [97_500]]);
    expect(waiting.state[0]?.fired?.found).toEqual({ kind: "live" });
  });

  it("打开页面后的第一个价格就已越过：触发，并注明是打开时发现的", () => {
    const { state } = run([alertAt(97_000)], [tick(96_000)], null);
    expect(state[0]?.fired?.found).toEqual({ kind: "opened" });
  });
});

describe("填的价位", () => {
  it.each([
    ["100000", 100_000],
    [" $100,000 ", 100_000],
    ["97412.55", 97_412.6],
    ["１００，０００", 100_000],
  ])("%s → %d", (raw, expected) => {
    expect(parseTarget(raw)).toBe(expected);
  });

  it.each(["", "abc", "0", "-5", "1e5", "10万", "0.01"])("读不懂：%s", (raw) => {
    expect(parseTarget(raw)).toBeNull();
  });
});

describe("增删", () => {
  it("高于现价等涨到，低于现价等跌到；新的排在前面", () => {
    const up = addAlert([], { target: 100_000, note: null }, START, LIMITS);
    if (!up.ok) throw new Error(up.reason);
    const down = addAlert(up.alerts, { target: 95_000, note: "裸 POC（月）" }, START, LIMITS);
    if (!down.ok) throw new Error(down.reason);
    expect(down.alerts).toMatchObject([
      { target: 95_000, side: "down", note: "裸 POC（月）", setMs: START.ts_ms, fired: null },
      { target: 100_000, side: "up", note: null },
    ]);
    expect(new Set(down.alerts.map((alert) => alert.id)).size).toBe(2);
  });

  it.each([
    ["还没有实时价", [], 100_000, null, "no_price"],
    ["就是现价", [], START.price, START, "same_price"],
    ["多打了位数", [], 1_000_000, START, "too_far"],
    ["少打了位数", [], 9_000, START, "too_far"],
    ["已经设过", [alertAt(98_000)], 98_000, START, "duplicate"],
    ["条数满了", [alertAt(98_000), alertAt(98_100), firedAt(98_200)], 99_000, START, "full"],
  ] as const)("拒绝：%s", (_name, alerts, target, price, reason) => {
    expect(addAlert(alerts, { target, note: null }, price, LIMITS)).toEqual({ ok: false, reason });
    expect(checkTarget(alerts, target, price?.price ?? null, LIMITS)).toBe(reason);
  });

  it("触发过的价位再设一次：顶替旧的那条，方向按现在的价格重新定，条数满了也行", () => {
    const alerts = [alertAt(98_100), alertAt(98_200), firedAt(98_000)];
    const result = addAlert(alerts, { target: 98_000, note: null }, tick(98_500, 9), LIMITS);
    if (!result.ok) throw new Error(result.reason);
    expect(result.alerts).toHaveLength(3);
    expect(result.alerts[0]).toMatchObject({ target: 98_000, side: "down", fired: null });
  });

  it("清掉已触发的只留等待中的；「知道了」把触发过的标成看过", () => {
    const alerts = [alertAt(98_000), firedAt(97_500)];
    expect(clearFired(alerts)).toEqual([alertAt(98_000)]);
    const seen = markSeen(alerts);
    expect(seen.map((alert) => alert.fired?.seen ?? null)).toEqual([null, true]);
    expect(markSeen(seen)).toBe(seen);
  });

  it("「刚触发的」只认原来在等的：不认识的、早就触发的都不算", () => {
    expect(newlyFired([alertAt(98_000)], [firedAt(98_000), firedAt(97_500)]).map((a) => a.target)).toEqual([98_000]);
    expect(newlyFired([firedAt(98_000)], [firedAt(98_000)])).toEqual([]);
  });
});
