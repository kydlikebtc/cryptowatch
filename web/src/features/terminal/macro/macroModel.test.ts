import { describe, expect, it } from "vitest";

import { p4Fixture } from "../../../test/fixtures.ts";
import { fmtCountdown, isCalendar, macroReading, offTag, showsWeekChange, upcomingEvents } from "./macroModel.ts";

const block = p4Fixture("macro").payload;
const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

function item(id: string) {
  const found = block.items.find((entry) => entry.id === id);
  if (found === undefined) throw new Error(`夹具里没有 ${id}`);
  return found;
}

describe("倒计时文案", () => {
  it.each([
    [0, "不足 1 分钟"],
    [MIN - 1, "不足 1 分钟"],
    [MIN, "1 分钟"],
    [HOUR - 1, "59 分钟"],
    [HOUR, "1 小时 0 分"],
    [DAY - 1, "23 小时 59 分"],
    [DAY, "1 天 0 小时"],
    [4 * DAY + 3 * HOUR + 59 * MIN, "4 天 3 小时"],
  ])("%d 毫秒 → %s", (ms, text) => {
    expect(fmtCountdown(ms)).toBe(text);
  });
});

describe("数值写法", () => {
  it("净实现盈亏带正负号与状态色", () => {
    expect(macroReading(item("onchain_pnl"))).toEqual({ text: "+$684.0M", tone: "up" });
    expect(macroReading({ ...item("onchain_pnl"), value: -20.283 })).toEqual({ text: "−$20.28B", tone: "down" });
    expect(macroReading({ ...item("onchain_pnl"), value: 0 })).toEqual({ text: "$0", tone: "flat" });
  });

  it("美元价、币天与其余单位", () => {
    expect(macroReading(item("nasdaq"))).toEqual({ text: "$612.35", tone: "flat" });
    expect(macroReading(item("onchain_cdd"))).toEqual({ text: "8.42 百万币天", tone: "flat" });
    expect(macroReading(item("stablecoin_cap"))).toEqual({ text: "$312.48B", tone: "flat" });
  });

  it("没有数值就是占位符，不显示 0", () => {
    expect(macroReading({ ...item("nasdaq"), value: null })).toEqual({ text: "—", tone: "na" });
  });
});

describe("条目的取舍", () => {
  it("7 日变化：有值就显示；没值但有明细的条目不留一个空位", () => {
    expect(showsWeekChange(item("nasdaq"))).toBe(true);
    expect(showsWeekChange(item("onchain_pnl"))).toBe(false);
    expect(showsWeekChange({ ...item("nasdaq"), change_7d_pct: null })).toBe(true);
  });

  it("未接入与暂不可用分开说", () => {
    expect(offTag("未接入：待数据授权")).toBe("未接入");
    expect(offTag(null)).toBe("未接入");
    expect(offTag("HTTP 503")).toBe("暂不可用");
  });

  it("日历条目按 id 认", () => {
    expect(block.items.filter(isCalendar).map((entry) => entry.id)).toEqual(["econ_calendar"]);
  });
});

describe("接下来的事件", () => {
  const [first, second] = block.events;
  if (first === undefined || second === undefined) throw new Error("夹具里至少要有两个事件");

  it("只留还没到的，最多取前几个", () => {
    expect(upcomingEvents(block.events, first.ts_ms - 1, 2)).toEqual([first, second]);
    expect(upcomingEvents(block.events, first.ts_ms, 3)[0]).toEqual(second);
    expect(upcomingEvents(block.events, Number.MAX_SAFE_INTEGER, 3)).toEqual([]);
  });

  it("乱序也按时刻排，且不改动传入的数组", () => {
    const shuffled = [second, first];
    expect(upcomingEvents(shuffled, 0, 3)).toEqual([first, second]);
    expect(shuffled).toEqual([second, first]);
  });
});
