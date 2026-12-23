import { describe, expect, it } from "vitest";

import type { SentinelEvent } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import {
  EMPTY_TRACK,
  atLeast,
  expireFresh,
  filterEvents,
  nextExpiry,
  notificationOf,
  planAlerts,
  trackEvents,
} from "./sentinelModel.ts";

const EVENTS = blockFixture("sentinels").payload.events;
const CONFIG = { highlightMs: 60_000, seenMax: 400, freshMaxAgeMs: Number.POSITIVE_INFINITY };
const T0 = 1_000_000;

function event(id: string, patch: Partial<SentinelEvent> = {}): SentinelEvent {
  return { ...EVENTS[0]!, id: id.padEnd(16, "0"), ...patch };
}

describe("atLeast", () => {
  it("严重度由低到高：提示 < 注意 < 告警", () => {
    expect(atLeast("warn", "warn")).toBe(true);
    expect(atLeast("alert", "warn")).toBe(true);
    expect(atLeast("info", "warn")).toBe(false);
    expect(atLeast("info", "info")).toBe(true);
  });
});

describe("filterEvents · 类别与方向筛选", () => {
  it("不筛选时原样返回，顺序不变", () => {
    expect(filterEvents(EVENTS, new Set(), "all")).toEqual(EVENTS);
  });

  it("关掉的类别不显示", () => {
    const shown = filterEvents(EVENTS, new Set(["structure", "system"]), "all");
    expect(shown.map((e) => e.cat)).not.toContain("structure");
    expect(shown.map((e) => e.cat)).not.toContain("system");
    expect(shown).toHaveLength(6);
  });

  it("按方向筛选：偏多 / 偏空 / 无方向", () => {
    expect(filterEvents(EVENTS, new Set(), "up").map((e) => e.rule_id)).toEqual(["box_breakout", "new_trap"]);
    expect(filterEvents(EVENTS, new Set(), "down")).toHaveLength(5);
    expect(filterEvents(EVENTS, new Set(), "none")).toHaveLength(4);
  });

  it("两个条件同时生效", () => {
    const shown = filterEvents(EVENTS, new Set(["market"]), "down");
    expect(shown.map((e) => e.rule_id)).toEqual(["pivot_confirmed", "trap_state", "cvd_divergence"]);
  });
});

describe("trackEvents · 新事件判定", () => {
  it("第一轮只建立基线：打开页面时已有的事件不算新", () => {
    const step = trackEvents(EMPTY_TRACK, EVENTS, T0, CONFIG);
    expect(step.fresh).toEqual([]);
    expect(step.state.seen?.size).toBe(EVENTS.length);
    expect(step.state.freshUntil.size).toBe(0);
  });

  it("之后没见过的 id 算新事件，并登记高亮到期时间", () => {
    const base = trackEvents(EMPTY_TRACK, EVENTS, T0, CONFIG).state;
    const added = event("aa");
    const step = trackEvents(base, [added, ...EVENTS], T0 + 5_000, CONFIG);
    expect(step.fresh).toEqual([added]);
    expect(step.state.freshUntil).toEqual(new Map([[added.id, T0 + 65_000]]));
    expect(step.state.seen?.has(added.id)).toBe(true);
  });

  it("同一轮数据再来一次不会重复判新；没有新事件时状态对象不变", () => {
    const base = trackEvents(EMPTY_TRACK, EVENTS, T0, CONFIG).state;
    const once = trackEvents(base, [event("aa"), ...EVENTS], T0, CONFIG).state;
    const again = trackEvents(once, [event("aa"), ...EVENTS], T0 + 1, CONFIG);
    expect(again.fresh).toEqual([]);
    expect(again.state).toBe(once);
  });

  it("第一轮是空列表也算建立了基线：随后到的第一条就是新事件", () => {
    const base = trackEvents(EMPTY_TRACK, [], T0, CONFIG).state;
    expect(trackEvents(base, [event("aa")], T0, CONFIG).fresh).toHaveLength(1);
  });

  it("记住的 id 有上限，新的优先保留", () => {
    const small = { ...CONFIG, seenMax: 3 };
    let state = trackEvents(EMPTY_TRACK, [event("a1"), event("a2")], T0, small).state;
    state = trackEvents(state, [event("b1"), event("b2"), event("a1")], T0, small).state;
    expect([...state.seen!]).toEqual([event("b1").id, event("b2").id, event("a1").id]);
  });

  it("基线之后才见到、但发生时刻已经很旧的事件不算新：只记为见过，不高亮也不提醒", () => {
    // 服务重启补算 / 从零重建时，块里会一次冒出一批没见过的历史事件（评审 S-03）。
    const aged = { ...CONFIG, freshMaxAgeMs: 600_000 };
    const now = T0 + 10_000_000;
    const base = trackEvents(EMPTY_TRACK, [], now, aged).state;
    const old = event("old", { ts_ms: now - 600_001 });
    const edge = event("edge", { ts_ms: now - 600_000 });
    const recent = event("new", { ts_ms: now - 30_000 });
    const step = trackEvents(base, [recent, edge, old], now, aged);
    expect(step.fresh).toEqual([recent, edge]);
    expect([...step.state.freshUntil.keys()]).toEqual([recent.id, edge.id]);
    expect(step.state.seen?.has(old.id)).toBe(true);
    // 下一轮它还在块里：已经见过，不会再判一次。
    expect(trackEvents(step.state, [recent, edge, old], now + 60_000, aged).fresh).toEqual([]);
  });

  it("一轮里只有旧事件：没有新事件，但都记为见过", () => {
    const aged = { ...CONFIG, freshMaxAgeMs: 600_000 };
    const base = trackEvents(EMPTY_TRACK, [], T0, aged).state;
    const old = event("old", { ts_ms: T0 - 3_600_000 });
    const step = trackEvents(base, [old], T0, aged);
    expect(step.fresh).toEqual([]);
    expect(step.state.freshUntil.size).toBe(0);
    expect(step.state.seen?.has(old.id)).toBe(true);
  });

  it("不改动传入的状态", () => {
    const base = trackEvents(EMPTY_TRACK, EVENTS, T0, CONFIG).state;
    const size = base.seen!.size;
    trackEvents(base, [event("aa"), ...EVENTS], T0, CONFIG);
    expect(base.seen!.size).toBe(size);
    expect(base.freshUntil.size).toBe(0);
  });
});

describe("expireFresh / nextExpiry · 高亮到期", () => {
  const base = trackEvents(EMPTY_TRACK, [], T0, CONFIG).state;
  const first = trackEvents(base, [event("aa")], T0, CONFIG).state;
  const both = trackEvents(first, [event("bb"), event("aa")], T0 + 10_000, CONFIG).state;

  it("到点的去掉，没到点的留着", () => {
    expect(nextExpiry(both)).toBe(T0 + 60_000);
    const later = expireFresh(both, T0 + 60_000);
    expect([...later.freshUntil.keys()]).toEqual([event("bb").id]);
    expect(nextExpiry(later)).toBe(T0 + 70_000);
    expect(expireFresh(later, T0 + 70_000).freshUntil.size).toBe(0);
  });

  it("没有到期的就原样返回；没有高亮时没有下一次到期", () => {
    expect(expireFresh(both, T0 + 1)).toBe(both);
    expect(nextExpiry(base)).toBeNull();
  });
});

describe("notificationOf / planAlerts · 提醒计划", () => {
  const warn = event("w1", { severity: "warn", title: "破位", lines: ["一", "二"], context: "箱内" });
  const info = event("i1", { severity: "info" });
  const alert = event("a1", { severity: "alert", context: null, lines: ["强平放量"] });
  const options = { sound: true, notify: true, minSeverity: "warn" as const, maxNotifications: 2 };

  it("通知内容：严重度 + 标题，正文是要点行加上下文行", () => {
    expect(notificationOf(warn)).toEqual({ title: "注意 · 破位", body: "一\n二\n箱内", tag: `sentinel:${warn.id}` });
    expect(notificationOf(alert).body).toBe("强平放量");
  });

  it("低于门槛的事件不响也不弹", () => {
    expect(planAlerts([info], options)).toEqual({ sound: false, notifications: [] });
    expect(planAlerts([], options)).toEqual({ sound: false, notifications: [] });
  });

  it("只对够格的事件提醒；两个开关各管各的", () => {
    expect(planAlerts([info, warn], options)).toEqual({ sound: true, notifications: [notificationOf(warn)] });
    expect(planAlerts([warn], { ...options, notify: false })).toEqual({ sound: true, notifications: [] });
    expect(planAlerts([warn], { ...options, sound: false }).sound).toBe(false);
    expect(planAlerts([warn], { ...options, sound: false }).notifications).toHaveLength(1);
  });

  it("一轮来得太多时只弹前几条，其余合成一条汇总", () => {
    const many = [warn, alert, event("w2", { severity: "warn" }), event("w3", { severity: "warn" })];
    const plan = planAlerts(many, options);
    expect(plan.notifications.map((n) => n.tag)).toEqual([
      `sentinel:${warn.id}`,
      `sentinel:${alert.id}`,
      "sentinel:more",
    ]);
    expect(plan.notifications[2]!.body).toBe("另有 2 条新事件，回到终端页查看");
  });
});
