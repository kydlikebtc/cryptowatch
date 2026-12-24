import { describe, expect, it } from "vitest";

import { TERMINAL_BLOCK_NAMES } from "../../contract/index.ts";
import type { BlockName, TerminalBlockName } from "../../contract/index.ts";
import type { BlockState, BlocksState } from "../../data/blockStore.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { buildTerminalAlerts } from "./terminalAlerts.ts";

const FACTORS = { delayedFactor: 1.5, staleFactor: 3 };
const T0 = 1_797_674_400_000;
const NOW = T0 + 30_000;

type AnyState = BlockState<BlockName>;

const IDLE: AnyState = { status: "idle", envelope: null, error: null, fetchedAtMs: null, refreshing: false };

const market = blockFixture("market");
/** 夹具里有一个异常的数据源；默认场景先把它拿掉，单独的用例再放回来。 */
const healthyMarket = {
  ...market,
  payload: { ...market.payload, data_health: market.payload.data_health.filter((source) => source.ok) },
};

function ready(name: BlockName): AnyState {
  const envelope = name === "market" ? healthyMarket : blockFixture(name);
  return { status: "ready", envelope, error: null, fetchedAtMs: T0, refreshing: false };
}

/** 终端九个块全部就绪；妖币页的两个块保持未加载。overrides 覆盖个别块。 */
function states(overrides: Partial<Record<TerminalBlockName, Partial<AnyState>>> = {}): BlocksState {
  const base: Record<string, AnyState> = { squeeze: IDLE, core: IDLE };
  for (const name of TERMINAL_BLOCK_NAMES) base[name] = { ...ready(name), ...overrides[name] };
  return base as unknown as BlocksState;
}

function alertsOf(blocks: BlocksState, nowMs = NOW) {
  return buildTerminalAlerts({ states: blocks, nowMs }, FACTORS);
}

describe("buildTerminalAlerts", () => {
  it("全部新鲜、数据源正常：没有告警", () => {
    expect(alertsOf(states())).toEqual([]);
  });

  it("延迟与过期各汇总成一条，列出是哪些块、多久没更新；过期排在最前", () => {
    // 60 秒节奏的块：100 秒算延迟；再把期权（300 秒节奏）单独拨到过期。
    const options = blockFixture("options");
    const stale = { envelope: { ...options, generated_ms: T0 - 1_000_000 } };
    const alerts = alertsOf(states({ options: stale }), T0 + 100_000);
    expect(alerts.map((a) => [a.kind, a.level, a.title])).toEqual([
      ["age", "danger", "BTC 终端 · 数据过期"],
      ["age", "warn", "BTC 终端 · 数据延迟"],
    ]);
    expect(alerts[0]!.detail).toContain("期权（18 分钟前）");
    expect(alerts[0]!.detail).toContain("3 倍");
    expect(alerts[1]!.detail).toContain("行情概览（1 分钟前）");
    expect(alerts[1]!.detail).toContain("哨兵");
    // 900 秒节奏的拐点块与 3600 秒的宏观块此时仍然新鲜。
    expect(alerts[1]!.detail).not.toContain("拐点");
    expect(alerts[1]!.detail).not.toContain("宏观");
  });

  it("只汇总终端页的块：妖币雷达与系统状态再旧也不出现在这里", () => {
    const blocks = { ...states(), squeeze: { ...ready("squeeze") }, core: { ...ready("core") } } as BlocksState;
    const alerts = alertsOf(blocks, T0 + 50_000);
    expect(alerts).toEqual([]);
    expect(JSON.stringify(alertsOf(blocks, T0 + 10_000_000))).not.toContain("妖币");
  });

  it("刚回到页面、旧数据还在对账（loading）的块不报延迟", () => {
    const blocks = states({ derivatives: { status: "loading", refreshing: true } });
    const alerts = alertsOf(blocks, T0 + 100_000);
    expect(alerts.find((a) => a.title.includes("数据延迟"))!.detail).not.toContain("衍生品");
  });

  it("内容早、但当时还在正常确认（回放抽稀过的快照）：不报；真停更的按最后确认时刻报", () => {
    const envelope = { ...blockFixture("range"), generated_ms: T0 - 300_000 };
    const fine = states({ range: { envelope, confirmedMs: NOW - 10_000 } });
    expect(alertsOf(fine)).toEqual([]);
    const stopped = alertsOf(states({ range: { envelope, confirmedMs: NOW - 240_000 } }));
    expect(stopped).toHaveLength(1);
    expect(stopped[0]!.detail).toContain("动态箱体与波段（4 分钟前）");
  });

  it("回放时不出「部分数据暂缺」：横幅已经写了哪些块当时没有快照", () => {
    const empty = { status: "no_data", envelope: null } as const;
    const input = { states: states({ range: empty }), nowMs: NOW };
    expect(buildTerminalAlerts({ ...input, replaying: true }, FACTORS)).toEqual([]);
    expect(buildTerminalAlerts(input, FACTORS)).toHaveLength(1);
  });

  it("读取失败：相同原因的块合并成一句，有无旧数据都算", () => {
    const blocks = states({
      options: { error: "服务器返回错误（502 bad_gateway），稍后会自动重试。" },
      macro: { status: "error", envelope: null, error: "服务器返回错误（502 bad_gateway），稍后会自动重试。" },
      pivots: { error: "网络连接失败，稍后会自动重试。" },
    });
    const alert = alertsOf(blocks).find((a) => a.kind === "refresh");
    expect(alert).toMatchObject({ level: "warn", title: "BTC 终端 · 读取失败" });
    expect(alert!.detail).toBe(
      "期权、宏观：服务器返回错误（502 bad_gateway），稍后会自动重试。；拐点：网络连接失败，稍后会自动重试。",
    );
  });

  it("部分块还没有数据：提示是哪些；全部都没有时不重复（各卡片自己会说明）", () => {
    const empty = { status: "no_data", envelope: null } as const;
    const some = alertsOf(states({ range: empty, pivots: empty, sentinels: empty }));
    expect(some).toHaveLength(1);
    expect(some[0]).toMatchObject({ kind: "missing", level: "info", title: "BTC 终端 · 部分数据暂缺" });
    expect(some[0]!.detail).toContain("动态箱体与波段、拐点、哨兵");

    const all = Object.fromEntries(TERMINAL_BLOCK_NAMES.map((name) => [name, empty]));
    expect(alertsOf(states(all))).toEqual([]);
  });

  it("行情服务的数据源异常：列出来源、原因与上次成功时间", () => {
    const total = market.payload.data_health.length;
    const alert = alertsOf(states({ market: { envelope: market } })).find((a) => a.kind === "source");
    expect(alert).toMatchObject({ level: "warn", title: `行情数据源异常（1/${total}）` });
    expect(alert!.detail).toBe("bybit.ws：连接中断，正在重连（第 2 次）（上次成功 3 分钟前）");
  });

  it("「上次成功」按那一块的生成时刻算：回放抽稀过的快照，5 秒前的失败不说成 50 分钟前", () => {
    const nowMs = T0 + 50 * 60_000;
    const failed = (name: "market" | "hl_positions", source: string, agoMs: number): Partial<AnyState> => {
      const base = blockFixture(name);
      const row = { source, ok: false, last_ok_ms: T0 - agoMs, latency_ms: null, error: "连接超时" };
      const envelope = { ...base, payload: { ...base.payload, data_health: [row] } } as AnyState["envelope"];
      return { envelope, confirmedMs: nowMs - 30_000 };
    };
    const blocks = states({
      market: failed("market", "binance.rest", 5_000),
      hl_positions: failed("hl_positions", "okx.v5", 7 * 60_000),
    });
    const input = { states: blocks, nowMs, replaying: true };
    const details = buildTerminalAlerts(input, FACTORS).filter((a) => a.kind === "source").map((a) => a.detail);
    expect(details).toEqual(["binance.rest：连接超时（上次成功 刚刚）", "okx.v5：连接超时（上次成功 7 分钟前）"]);
  });

  it("块还没加载（idle）时什么都不报", () => {
    const idle = Object.fromEntries(TERMINAL_BLOCK_NAMES.map((name) => [name, IDLE]));
    expect(alertsOf(states(idle))).toEqual([]);
  });
});
