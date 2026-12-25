import { describe, expect, it } from "vitest";

import { BLOCK_NAMES } from "../../contract/index.ts";
import type { BlockName } from "../../contract/index.ts";
import type { BlockState, BlocksState } from "../../data/blockStore.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { priceReminderAlerts, sentinelReminderAlerts, squeezeReminderAlerts } from "./reminderAlerts.ts";
import type { SentinelStates } from "./reminderAlerts.ts";

const FACTORS = { delayedFactor: 1.5, staleFactor: 3 };
/** 两个哨兵块的夹具都生成于 T0，60 秒一轮。 */
const T0 = 1_797_674_400_000;
const STALE = T0 + 200_000;
const MISMATCH = "数据版本不兼容（服务端 sentinels-9.0，当前页面版本较旧或较新），请刷新页面；仍然如此请联系管理员。";

type AnyState = BlockState<BlockName>;

const IDLE: AnyState = { status: "idle", envelope: null, error: null, fetchedAtMs: null, refreshing: false };

function ready(name: BlockName, patch: Partial<AnyState> = {}): AnyState {
  return { ...IDLE, status: "ready", envelope: blockFixture(name), fetchedAtMs: T0, ...patch };
}

function states(sentinels: Partial<AnyState> = {}, chain: Partial<AnyState> = {}): SentinelStates {
  const all = Object.fromEntries(BLOCK_NAMES.map((name) => [name, IDLE]));
  return {
    ...all,
    sentinels: ready("sentinels", sentinels),
    chain_sentinels: ready("chain_sentinels", chain),
  } as unknown as BlocksState;
}

const alertsOf = (blocks: SentinelStates, nowMs = T0 + 30_000) => sentinelReminderAlerts(blocks, nowMs, FACTORS);

describe("哨兵提醒可能收不到", () => {
  it("都在更新：不说；只是延迟（1.5 倍）也不说，免得一闪一闪", () => {
    expect(alertsOf(states())).toEqual([]);
    expect(alertsOf(states(), T0 + 100_000)).toEqual([]);
  });

  it("过期：合成一条，写明是哪一侧、多久没更新", () => {
    const alerts = alertsOf(states(), STALE);
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toMatchObject({ level: "warn", title: "哨兵提醒可能收不到" });
    expect(alerts[0]!.detail).toBe("很久没有更新：哨兵（3 分钟前）、链上哨兵（3 分钟前）");
  });

  it("只断了一侧：只点那一侧的名", () => {
    const fresh = { envelope: { ...blockFixture("sentinels"), generated_ms: STALE - 10_000 } };
    expect(alertsOf(states(fresh), STALE)[0]!.detail).toBe("很久没有更新：链上哨兵（3 分钟前）");
  });

  it("读不了（例如数据版本不兼容）：写原因，有没有旧数据都算；同一侧不说两遍", () => {
    const broken = { status: "error", envelope: null, error: MISMATCH } as const;
    expect(alertsOf(states(broken)).map((alert) => alert.detail)).toEqual([`哨兵：${MISMATCH}`]);
    expect(alertsOf(states({ error: MISMATCH }), STALE)[0]!.detail).toBe(
      `很久没有更新：链上哨兵（3 分钟前）；哨兵：${MISMATCH}`,
    );
  });

  it("从没拿到过数据、正在重试：错误一直留着，不随每次重试闪一下", () => {
    const retrying = { status: "loading", envelope: null, error: MISMATCH, refreshing: true } as const;
    expect(alertsOf(states(retrying))).toHaveLength(1);
  });

  it("手上有旧数据、正在对账：先不判断", () => {
    const settling = { status: "loading", refreshing: true, error: "网络连接失败，稍后会自动重试。" } as const;
    expect(alertsOf(states(settling, settling), STALE)).toEqual([]);
  });

  it("一侧还没有数据（没部署是常态）、或还没开始取：不说", () => {
    const empty = { status: "no_data", envelope: null } as const;
    expect(alertsOf(states({}, empty))).toEqual([]);
    expect(alertsOf(states(empty, {}))).toEqual([]);
    expect(alertsOf(states(IDLE, IDLE))).toEqual([]);
  });
});

describe("妖币提醒可能收不到", () => {
  const { generated_ms: madeMs, cadence_s: cadenceS } = blockFixture("squeeze");
  const at = (factor: number) => madeMs + factor * cadenceS * 1000;
  const alertsFor = (patch: Partial<AnyState>, nowMs: number) =>
    squeezeReminderAlerts({ ...ready("squeeze"), ...patch } as BlocksState["squeeze"], nowMs, FACTORS);

  it("刚好三倍间隔不说，超过才说；读不了时写原因；还没有数据不说", () => {
    expect(alertsFor({}, at(3))).toEqual([]);
    expect(alertsFor({}, at(3) + 1)).toMatchObject([
      { id: "reminder:squeeze", level: "warn", title: "妖币提醒可能收不到", detail: "很久没有更新：妖币雷达（30 分钟前）" },
    ]);
    expect(alertsFor({ error: MISMATCH }, at(1))[0]!.detail).toBe(`妖币雷达：${MISMATCH}`);
    expect(alertsFor({ status: "no_data", envelope: null }, at(1))).toEqual([]);
  });
});

describe("到价提醒可能收不到", () => {
  it("写明断了多久；没断不说", () => {
    expect(priceReminderAlerts(null, T0)).toEqual([]);
    const alerts = priceReminderAlerts(T0, T0 + 6 * 60_000);
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toMatchObject({ level: "warn", title: "到价提醒可能收不到" });
    expect(alerts[0]!.detail).toBe("实时价已经 6 分钟没有更新，恢复之前到价不会提醒。");
  });
});
