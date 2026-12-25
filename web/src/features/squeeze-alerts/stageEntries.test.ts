import { describe, expect, it } from "vitest";

import type { SqueezeBlock } from "../../contract/index.ts";
import { candidateAt, roundBlock, roundMs, signalAt } from "../../test/squeezeRounds.ts";
import { entriesOf, pickEntries, trackEntries } from "./stageEntries.ts";
import type { EntryTrack } from "./stageEntries.ts";

const LIMITS = { seenMax: 2_000 };
const round = roundBlock;

/** 依次喂几轮数据，返回每一轮里算作新的。 */
function feed(...blocks: readonly SqueezeBlock[]): readonly (readonly string[])[] {
  let track: EntryTrack | null = null;
  return blocks.map((block) => {
    const step = trackEntries(track, block, LIMITS);
    track = step.track;
    return step.fresh.map((entry) => `${entry.exchange}:${entry.sym}:${entry.stage}`);
  });
}

/** 第 1 轮：OKX 的 NOVA 进入点火。 */
const NEW = signalAt(1);

describe("entriesOf · 一份数据里有哪些「进入某阶段」", () => {
  it("信号与候选说的是同一次进入时只算一条，以信号为准", () => {
    const entries = entriesOf(round(0));
    const zeph = entries.filter((entry) => entry.sym === "ZEPH" && entry.exchange === "binance" && entry.stage === "PUMPING");
    expect(zeph).toHaveLength(1);
    expect(zeph[0]).toMatchObject({ signal: true, prevStage: "IGNITE", enteredMs: 1_797_669_000_000 });
  });

  it("旧规则停在同一阶段里也会重复记信号（来源阶段为 null）：没有候选的进入时刻佐证就不算进入", () => {
    const repeating = (rows: Parameters<typeof round>[1]): SqueezeBlock => {
      const block = round(2, rows);
      return { ...block, rules: { ...block.rules, signals: { ...block.rules.signals, repeat_in_stage: true } } };
    };
    const nova = (block: SqueezeBlock) => entriesOf(block).filter((entry) => entry.sym === "NOVA");
    const unclear = signalAt(2, { prev_stage_code: null });
    // 第 1 轮就进来了，第 2 轮只是又记了一条。
    const staying = candidateAt(1, { stage_code: "IGNITE" });
    expect(nova(repeating({ signals: [unclear], candidates: [staying] })).map((entry) => entry.enteredMs)).toEqual([roundMs(1)]);
    expect(nova(repeating({ signals: [unclear] }))).toEqual([]);
    // 候选说的正是这一轮进入、或信号写明了从哪来：算。
    expect(nova(repeating({ signals: [unclear], candidates: [candidateAt(2, { stage_code: "IGNITE" })] }))).toMatchObject([{ signal: true }]);
    expect(nova(repeating({ signals: [signalAt(2)] }))).toMatchObject([{ signal: true }]);
    // 现行规则只在进入时记：来源不明（断档后重新出现）也是进入。
    expect(nova(round(2, { signals: [unclear] }))).toMatchObject([{ signal: true, prevStage: null }]);
  });

  it("服务端说不清进入时刻的（null）不猜", () => {
    const unknown = candidateAt(1, { stage_entered_ms: null });
    expect(entriesOf(round(1, { candidates: [unknown] })).some((entry) => entry.sym === "NOVA")).toBe(false);
  });
});

describe("trackEntries · 哪些是新的", () => {
  it("第一份只当基线；之后只报新出现的，同一份再来一遍不重复", () => {
    const next = round(1, { signals: [NEW] });
    expect(feed(round(0), next, next, round(2, { signals: [NEW] }))).toEqual([[], ["okx:NOVA:IGNITE"], [], []]);
  });

  it("断线漏了几轮：恢复后一次补齐", () => {
    const later = signalAt(3, { exchange: "binance", stage_code: "STEALTH", prev_stage_code: null });
    expect(feed(round(0), round(4, { signals: [later, NEW] }))[1]).toEqual(["binance:NOVA:STEALTH", "okx:NOVA:IGNITE"]);
  });

  it("快照倒退：旧数据里多出来的不算新的；再回到原来那份也不重复；之后真正的新变化照报", () => {
    const old = signalAt(-2, { sym: "OLDY" });
    const pumped = signalAt(2, { stage_code: "PUMPING" });
    const before = round(1, { signals: [NEW] });
    const steps = feed(before, round(-1, { signals: [old] }), before, round(2, { signals: [pumped, NEW] }));
    expect(steps).toEqual([[], [], [], ["okx:NOVA:PUMPING"]]);
  });

  it("快照倒退：起点之后、手上从没见过的那几条也只记为见过，不拿旧数据当新消息", () => {
    const missed = signalAt(2, { sym: "MISSED" });
    expect(feed(round(0), round(5), round(3, { signals: [missed] }), round(5, { signals: [missed] }))).toEqual([[], [], [], []]);
  });

  it("服务端时钟快了一轮又改回来：之后的变化照报，不会一直等到那个时刻", () => {
    const back = signalAt(2);
    expect(feed(round(500), round(1), round(2, { signals: [back] }))[2]).toEqual(["okx:NOVA:IGNITE"]);
  });

  it("没见过、但发生在基线之前的（服务端补进来的历史）不算新的", () => {
    const backfilled = signalAt(0, { sym: "HIST", triggered_ms: roundMs(0) - 1 });
    const edge = signalAt(0, { sym: "EDGE" });
    expect(feed(round(0), round(1, { signals: [backfilled, edge] }))[1]).toEqual([]);
  });

  it("见过的只留最近的一批：来回多少轮都不会无限涨", () => {
    const step = trackEntries(null, round(0), { seenMax: 5 });
    expect(step.track.seen.size).toBe(5);
    const next = trackEntries(step.track, round(1, { signals: [NEW] }), { seenMax: 5 });
    expect(next.track.seen.size).toBe(5);
    expect(next.fresh.map((entry) => entry.sym)).toEqual(["NOVA"]);
  });
});

describe("改过名的合约", () => {
  it("升级前后代号从 RAYSOL 变成 RAY：同一次进入不重报，关注的照样认得", () => {
    const before = round(1, { signals: [signalAt(1, { sym: "RAYSOL" })] });
    const after = round(2, { signals: [signalAt(1, { sym: "RAY" })] });
    expect(feed(round(0), before, after)).toEqual([[], ["okx:RAY:IGNITE"], []]);
    expect(pickEntries(entriesOf(before), { stages: [], watch: ["RAY"] }).map((entry) => entry.sym)).toEqual(["RAY"]);
  });

  it("只在候选里的变化（如退回观察）也按现名认，关注名单对得上", () => {
    const back = (sym: string) => round(1, { candidates: [candidateAt(1, { sym, stage_code: "WATCH" })] });
    for (const sym of ["RAYSOL", "RAY"]) {
      const picked = pickEntries(entriesOf(back(sym)), { stages: [], watch: ["RAY"] });
      expect(picked).toMatchObject([{ sym: "RAY", stage: "WATCH", signal: false }]);
    }
  });
});

describe("pickEntries · 按设置挑出要提醒的", () => {
  const fresh = (() => {
    const start = trackEntries(null, round(0), LIMITS).track;
    const watched = candidateAt(1, { stage_code: "WATCH", squeeze_score: 41 });
    const ignite = signalAt(1, { sym: "AAA", score: 70 });
    const pumping = signalAt(1, { sym: "BBB", stage_code: "PUMPING", score: 90 });
    const quiet = candidateAt(1, { sym: "CCC", stage_code: "IGNITE" });
    return trackEntries(start, round(1, { signals: [ignite, pumping], candidates: [watched, quiet] }), LIMITS).fresh;
  })();
  const syms = (stages: Parameters<typeof pickEntries>[1]["stages"], watch: readonly string[]) =>
    pickEntries(fresh, { stages, watch }).map((entry) => entry.sym);

  it("选定阶段：以信号清单为准（6 小时内重复进入的不在清单里，不提醒）", () => {
    expect(syms(["IGNITE"], [])).toEqual(["AAA"]);
    expect(syms(["IGNITE", "PUMPING"], [])).toEqual(["BBB", "AAA"]);
    expect(syms([], [])).toEqual([]);
  });

  it("关注的标的：换到哪个阶段都提醒，包括退回观察、包括不在信号清单里的；排在最前面", () => {
    expect(syms([], ["NOVA"])).toEqual(["NOVA"]);
    expect(syms(["IGNITE"], ["NOVA", "CCC"])).toEqual(["CCC", "NOVA", "AAA"]);
  });

  it("又关注、又在选定阶段里：只算一条", () => {
    expect(syms(["IGNITE"], ["AAA"])).toEqual(["AAA"]);
  });
});
