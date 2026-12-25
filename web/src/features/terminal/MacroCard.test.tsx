import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { APP_CONFIG } from "../../config.ts";
import type { EnvelopeByBlock, MacroBlock, MacroItem } from "../../contract/index.ts";
import { p4Fixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { MacroCard } from "./MacroCard.tsx";

const envelope = p4Fixture("macro");
const [FIRST, SECOND] = envelope.payload.events;
if (FIRST === undefined || SECOND === undefined) throw new Error("夹具里至少要有两个事件");
const HOUR = 3_600_000;

function withPayload(change: Partial<MacroBlock>): EnvelopeByBlock["macro"] {
  return { ...envelope, payload: { ...envelope.payload, ...change } };
}

function withItem(id: string, change: Partial<MacroItem>): EnvelopeByBlock["macro"] {
  return withPayload({
    items: envelope.payload.items.map((item) => (item.id === id ? { ...item, ...change } : item)),
  });
}

async function renderCard(macro: EnvelopeByBlock["macro"] = envelope, nowMs?: number): Promise<FakeServices> {
  const services = fakeServices(nowMs === undefined ? { macro } : { macro, nowMs });
  await services.blockStore.refresh("macro");
  renderWithApp(<MacroCard />, { services });
  return services;
}

/** 按标题取一个条目。 */
function entry(title: string): HTMLElement {
  const found = screen.getByText(title).closest("li");
  if (found === null) throw new Error(`没有条目 ${title}`);
  return found;
}

function schedule(): HTMLElement {
  return screen.getByRole("list", { name: "接下来的宏观事件（北京时间）" });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("宏观卡 · 已接入的条目", () => {
  it("链上条目：数值、合计与分位、数据时刻、口径与许可署名", async () => {
    await renderCard();
    const pnl = entry("链上净实现盈亏");
    expect(pnl).toHaveTextContent("+$684.0M");
    expect(pnl).toHaveTextContent("近 7 日合计+31.2 亿美元");
    expect(pnl).toHaveTextContent("90 日分位71%");
    expect(pnl).toHaveTextContent("来源 Bitview");
    expect(pnl).toHaveTextContent("上一个完整 UTC 日");
    expect(within(pnl).getByText("链上数据：Bitview，CC BY 4.0")).toBeInTheDocument();
    expect(pnl).not.toHaveTextContent("7 日 —");
  });

  it("过期的条目保留数值并标「数据过期」，新鲜的不标", async () => {
    await renderCard();
    const cdd = entry("休眠币 CDD");
    expect(cdd).toHaveTextContent("8.42 百万币天");
    expect(within(cdd).getByText("数据过期")).toBeInTheDocument();
    expect(within(entry("链上净实现盈亏")).queryByText("数据过期")).not.toBeInTheDocument();
  });

  it("纳指代理：美元价、7 日变化、写明不是官方行情", async () => {
    await renderCard();
    const nasdaq = entry("纳指 100 代理（QQQ）");
    expect(nasdaq).toHaveTextContent("$612.35");
    expect(nasdaq).toHaveTextContent("7 日 +1.27%");
    expect(nasdaq).toHaveTextContent("非纳斯达克官方行情");
  });

  it("不接的条目写明原因且不显示数值", async () => {
    await renderCard();
    expect(entry("美股现货 ETF 净流")).toHaveTextContent("未接入—未接入：没有可向订阅用户展示的免费来源");
    expect(entry("Kalshi 隐含利率路径")).toHaveTextContent("未接入：待数据授权");
  });

  it("单个来源失败只影响自己的条目", async () => {
    await renderCard(
      withItem("nasdaq", { available: false, value: null, change_7d_pct: null, reason: "网络请求失败", note: null }),
    );
    expect(entry("纳指 100 代理（QQQ）")).toHaveTextContent("暂不可用—网络请求失败");
    expect(entry("链上净实现盈亏")).toHaveTextContent("+$684.0M");
  });

  it("一个条目都没有", async () => {
    await renderCard(withPayload({ items: [], events: [] }));
    expect(screen.getByText("暂无宏观条目")).toBeInTheDocument();
  });
});

describe("宏观卡 · 日历", () => {
  it("最近三个事件：北京时间、倒计时、暂定与未校验", async () => {
    await renderCard(envelope, FIRST.ts_ms - 5 * HOUR);
    const rows = within(schedule()).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("个人消费支出价格指数");
    // 同一张卡里「截至」用的是本机时区，所以事件时间就地写明是北京时间。
    expect(rows[0]).toHaveTextContent("12-23 21:30 北京时间");
    expect(rows[0]).toHaveTextContent("5 小时 0 分后");
    expect(rows[0]).not.toHaveTextContent("未校验");
    expect(rows[1]).toHaveTextContent("非农就业");
    expect(rows[1]).toHaveTextContent("未校验");
    expect(rows[2]).toHaveTextContent("暂定");
    expect(rows[2]).not.toHaveTextContent("未校验");
  });

  it("超过三个只列前三个", async () => {
    const later = { ...SECOND, id: "cpi-2027-02-10", kind: "cpi" as const, title: "消费者价格指数", ts_ms: SECOND.ts_ms + 40 * 24 * HOUR };
    await renderCard(withPayload({ events: [...envelope.payload.events, later] }), FIRST.ts_ms - HOUR);
    expect(within(schedule()).getAllByRole("listitem")).toHaveLength(3);
    expect(screen.queryByText("消费者价格指数")).not.toBeInTheDocument();
  });

  it("倒计时自己走；事件一到就换成下一个，不等新数据", async () => {
    vi.useFakeTimers();
    const services = await renderCard(envelope, FIRST.ts_ms - 2 * 60_000);
    expect(entry("下一重要宏观事件")).toHaveTextContent("2 分钟");
    act(() => {
      services.clock.nowMs = FIRST.ts_ms;
      vi.advanceTimersByTime(APP_CONFIG.health.tickMs);
    });
    const rows = within(schedule()).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("非农就业");
    expect(entry("下一重要宏观事件")).toHaveTextContent("16 天 0 小时");
  });

  it("所列事件都过去了：说明在等更新，不显示负的倒计时", async () => {
    await renderCard(envelope, 1_900_000_000_000);
    expect(entry("下一重要宏观事件")).toHaveTextContent("所列事件都已过去，等待下一次更新");
    expect(screen.queryByRole("list", { name: /接下来的宏观事件/ })).not.toBeInTheDocument();
  });

  it("日历条目不可用时不画日程", async () => {
    await renderCard(
      withItem("econ_calendar", { available: false, value: null, reason: "未来 45 天内没有已知日程", note: null }),
    );
    expect(entry("下一重要宏观事件")).toHaveTextContent("未来 45 天内没有已知日程");
    expect(screen.queryByRole("list", { name: /接下来的宏观事件/ })).not.toBeInTheDocument();
  });

  it("卡片小字写明日历没有预期值与实际值", async () => {
    await renderCard();
    expect(screen.getByText(/只有日程，没有预期值与实际值/)).toBeInTheDocument();
  });
});
