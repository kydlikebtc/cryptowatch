import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../../../config.ts";
import type { MacroEvent } from "../../../contract/index.ts";
import { p4Fixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../../test/render.tsx";
import { renderTerminal } from "../../../test/terminal.tsx";
import { MacroKpi } from "./MacroKpi.tsx";
import { nextBigEvents } from "./macroModel.ts";

const HOUR = 3_600_000;
const macro = p4Fixture("macro");
const [sample] = macro.payload.events;

function event(id: string, inHours: number, over: Partial<MacroEvent> = {}): MacroEvent {
  return { ...sample!, id, title: id, ts_ms: FIXTURE_NOW_MS + inHours * HOUR, ...over };
}

function withEvents(...events: readonly MacroEvent[]) {
  return { macro: { ...macro, payload: { ...macro.payload, events: [...events] } } };
}

function cell(): HTMLElement | null {
  return within(screen.getByRole("region", { name: "关键指标" })).queryByRole("group", { name: "宏观倒计时" });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("nextBigEvents", () => {
  const { kpiWindowMs } = APP_CONFIG.terminal.macro;
  const ids = (events: readonly MacroEvent[]) =>
    nextBigEvents(events, FIXTURE_NOW_MS, kpiWindowMs).map((row) => row.id);

  it("只留 24 小时内、还没到、高重要度的，按时刻先后", () => {
    expect(
      ids([event("晚", 20), event("早", 2), event("中等", 1, { importance: "med" }), event("已过", -1), event("太远", 25)]),
    ).toEqual(["早", "晚"]);
  });

  it("刚好 24 小时算在内；此刻正在公布的不算「还没到」", () => {
    expect(ids([event("边界", 24), event("正点", 0)])).toEqual(["边界"]);
  });
});

describe("KPI 条 · 宏观倒计时", () => {
  it("24 小时内有高重要度事件：显示名称、倒计时与北京时间", async () => {
    await renderTerminal(withEvents(event("议息会议声明", 5.2), event("非农就业", 30)));
    expect(cell()).toHaveTextContent("5 小时 12 分");
    expect(cell()).toHaveTextContent("议息会议声明");
    expect(cell()).toHaveTextContent("北京时间");
    expect(cell()).not.toHaveTextContent("非农就业");
    expect(cell()).not.toHaveTextContent("未校验");
  });

  it("没有这样的事件时整格不出现", async () => {
    await renderTerminal(withEvents(event("非农就业", 30), event("耐用品订单", 3, { importance: "med" })));
    expect(cell()).toBeNull();
  });

  it("暂定与未校验都标出来；不止一个时写明还有几个", async () => {
    await renderTerminal(
      withEvents(event("CPI", 3, { tentative: true, verified: false, verified_ms: null }), event("零售销售", 3.5)),
    );
    expect(within(cell()!).getByText("暂定")).toBeInTheDocument();
    expect(within(cell()!).getByText("未校验")).toBeInTheDocument();
    // 两个标记挨在一起放在右侧，不各占一头。
    expect(within(cell()!).getByText("暂定").parentElement).toHaveClass("fresh");
    expect(cell()).toHaveTextContent("24 小时内还有 1 个");
  });

  it("取自年度日程表、但对照过官方原文的日期不算「未校验」", async () => {
    const checkedMs = FIXTURE_NOW_MS - 24 * HOUR;
    await renderTerminal(withEvents(event("非农就业", 3, { tentative: false, verified: false, verified_ms: checkedMs })));
    expect(cell()).toHaveTextContent("非农就业");
    expect(cell()).not.toHaveTextContent("未校验");
  });

  it("时间走到公布时刻后，这一格自己消失", async () => {
    const { macro: reply } = withEvents(event("CPI", 1));
    const services = fakeServices({ macro: reply });
    await services.blockStore.refresh("macro");
    vi.useFakeTimers();
    renderWithApp(<MacroKpi />, { services });
    expect(screen.getByRole("group", { name: "宏观倒计时" })).toHaveTextContent("1 小时 0 分");
    services.clock.nowMs += HOUR;
    act(() => {
      vi.advanceTimersByTime(APP_CONFIG.health.tickMs);
    });
    expect(screen.queryByRole("group", { name: "宏观倒计时" })).not.toBeInTheDocument();
  });
});
