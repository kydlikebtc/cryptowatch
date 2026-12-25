import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SentinelEvent } from "../../../contract/index.ts";
import { PREFS_KEY } from "../../../lib/prefs.ts";
import { stubAudioContext, stubNotification } from "../../../test/browserAlerts.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../../test/render.tsx";
import type { FakeOptions, FakeServices } from "../../../test/render.tsx";
import { panel, renderTerminal as renderPage } from "../../../test/terminal.tsx";

const sentinels = blockFixture("sentinels");
const EVENTS = sentinels.payload.events;

/** 这个文件只看行情侧：链上侧的块固定为没有数据；两块合并的用例在 SentinelMerge.test.tsx。 */
const renderTerminal = (opts: FakeOptions = {}) => renderPage({ chain_sentinels: null, ...opts });

function withEvents(events: readonly SentinelEvent[]) {
  return { ...sentinels, payload: { ...sentinels.payload, events: [...events] } };
}

function newEvent(n: number, patch: Partial<SentinelEvent> = {}): SentinelEvent {
  const id = `feed${String(n).padStart(12, "0")}`;
  return { ...EVENTS[0]!, id, ts_ms: FIXTURE_NOW_MS, title: `新事件 ${n}`, severity: "warn", ...patch };
}

/** 模拟服务端换了一轮数据：页面重新拉取 sentinels 块。 */
async function push(services: FakeServices, events: readonly SentinelEvent[]): Promise<void> {
  const envelope = withEvents(events);
  services.replies.sentinels = { status: "ok", envelope, etag: `"push-${events.length}-${events[0]?.id ?? ""}"` };
  await act(async () => {
    await services.blockStore.refresh("sentinels");
  });
}

function items(card: HTMLElement): HTMLElement[] {
  return within(card).queryAllByTestId("sentinel-item");
}

function storedPrefs(): Record<string, unknown> {
  return JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? "{}") as Record<string, unknown>;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("哨兵体检抽屉与列表", () => {
  it("打开着抽屉时那条事件被挤出列表：抽屉不消失，关掉后焦点回到哨兵卡片", async () => {
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    const target = items(card).find((item) => item.textContent.includes("price_spike"))!;
    await userEvent.click(within(target).getByRole("button", { name: /近 30 日/ }));
    expect(screen.getByRole("dialog", { name: "哨兵体检" })).toHaveTextContent("price_spike");

    await push(services, [newEvent(1, { rule_id: "box_breakout" })]);
    expect(items(card)).toHaveLength(1);
    expect(screen.getByRole("dialog", { name: "哨兵体检" })).toHaveTextContent("price_spike");

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(card.contains(document.activeElement)).toBe(true);
  });
});

describe("终端页 · 哨兵流", () => {
  it("最新的在前，每条有严重度、类别、方向、要点、上下文行与明细", async () => {
    await renderTerminal();
    const card = panel("哨兵");
    const list = items(card);
    expect(list).toHaveLength(14);
    expect(within(card).getByTestId("sentinel-meta")).toHaveTextContent("显示 14 / 14 条");
    const first = list[0]!;
    expect(first).toHaveTextContent("注意结构");
    expect(first).toHaveTextContent("偏多");
    expect(first).toHaveTextContent("5 小时前");
    expect(first).toHaveTextContent("1H 箱体向上破位@ 97,290");
    expect(first).toHaveTextContent("收盘价越过确认位 97,275");
    expect(first).toHaveTextContent("4H 箱体内，现价在价值区内");
    expect(first).toHaveTextContent("确认位97,275");
    expect(first).toHaveTextContent("规则box_breakout");
    expect(card).toHaveTextContent("自定基线（sentinel-rules-v2）");
  });

  it("严重度分色：提示 / 注意 / 告警 各有自己的样式类", async () => {
    await renderTerminal({ sentinels: withEvents([...EVENTS, { ...EVENTS[0]!, id: "feed000000000000", ts_ms: 1, price: null }]) });
    const list = items(panel("哨兵"));
    expect(list[0]).toHaveClass("sev--warn");
    expect(list[1]).toHaveClass("sev--info");
    expect(list[1]).toHaveTextContent("提示期权");
    expect(list[3]).toHaveClass("sev--alert");
    expect(list[3]).toHaveTextContent("告警行情");
    // 取不到现价的事件不显示价格。
    expect(list.at(-1)).not.toHaveTextContent("@");
    expect(list.at(-2)).toHaveTextContent("@");
  });

  it("上下文行缺失时明确说明，不留空", async () => {
    await renderTerminal({ sentinels: withEvents([{ ...EVENTS[0]!, context: null, lines: [], kv: [] }]) });
    expect(items(panel("哨兵"))[0]).toHaveTextContent("箱体状态暂不可用");
  });

  it("事件文案一律按纯文本渲染：带标签的内容原样显示，不会变成元素", async () => {
    const evil = {
      ...EVENTS[0]!,
      title: "<img src=x onerror=alert(1)>",
      lines: ["<b>加粗</b>"],
      context: "<script>alert(2)</script>",
      kv: [["<i>键</i>", "<a href='javascript:alert(3)'>值</a>"]] as [string, string][],
    };
    await renderTerminal({ sentinels: withEvents([evil]) });
    const card = panel("哨兵");
    expect(within(card).getByText("<img src=x onerror=alert(1)>", { exact: false })).toBeInTheDocument();
    expect(within(card).getByText("<b>加粗</b>")).toBeInTheDocument();
    expect(within(card).getByText("<script>alert(2)</script>")).toBeInTheDocument();
    expect(card.querySelector("img, script, b, i, a")).toBeNull();
  });

  it("还没有事件时说明", async () => {
    await renderTerminal({ sentinels: withEvents([]) });
    expect(within(panel("哨兵")).getByText("还没有哨兵事件")).toBeInTheDocument();
  });
});

describe("终端页 · 哨兵流 · 筛选", () => {
  it("类别筛选：数字是近 24 小时计数，关掉后该类别的事件隐藏", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    const cats = within(card).getByRole("group", { name: "类别筛选" });
    expect(
      within(cats)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["结构3", "行情4", "衍生品0", "持仓1", "期权1", "系统0"]);
    const structure = within(cats).getByRole("button", { name: /结构/ });
    expect(structure).toHaveAttribute("aria-pressed", "true");
    await user.click(structure);
    expect(structure).toHaveAttribute("aria-pressed", "false");
    expect(items(card)).toHaveLength(10);
    expect(within(card).getByTestId("sentinel-meta")).toHaveTextContent("显示 10 / 14 条");
    await user.click(structure);
    expect(items(card)).toHaveLength(14);
  });

  it("方向筛选：偏多 / 偏空 / 无方向 / 全部", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    expect(within(card).getByRole("radio", { name: "全部" })).toBeChecked();
    await user.click(within(card).getByRole("radio", { name: "偏空" }));
    expect(items(card)).toHaveLength(6);
    await user.click(within(card).getByRole("radio", { name: "偏多" }));
    expect(items(card).map((li) => li.querySelector(".sev__title")?.textContent)).toEqual([
      "1H 箱体向上破位@ 97,290",
      "币安出现集中进场的多单@ 98,320",
    ]);
    await user.click(within(card).getByRole("radio", { name: "无方向" }));
    expect(items(card)).toHaveLength(6);
    await user.click(within(card).getByRole("radio", { name: "全部" }));
    expect(items(card)).toHaveLength(14);
  });

  it("筛到一条都不剩时说明", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    await user.click(within(card).getByRole("button", { name: /持仓/ }));
    await user.click(within(card).getByRole("button", { name: /结构/ }));
    await user.click(within(card).getByRole("radio", { name: "偏多" }));
    expect(within(card).getByText("当前筛选下没有事件")).toBeInTheDocument();
  });
});

describe("终端页 · 哨兵流 · 新事件高亮", () => {
  it("打开页面时已有的事件不高亮；之后到的新事件高亮并标「新」，到时间后撤掉", async () => {
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    expect(card.querySelector(".is-fresh")).toBeNull();
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await push(services, [newEvent(1), ...EVENTS]);
    const first = items(card)[0]!;
    expect(first).toHaveTextContent("新事件 1");
    expect(first).toHaveClass("is-fresh");
    expect(within(first).getByText("新")).toBeInTheDocument();
    expect(card.querySelectorAll(".is-fresh")).toHaveLength(1);
    // 同一轮数据再来一次，不会重复判新、也不会延长高亮。
    await push(services, [newEvent(1), ...EVENTS]);
    act(() => {
      services.clock.nowMs += 60_000;
      vi.advanceTimersByTime(60_000);
    });
    expect(card.querySelector(".is-fresh")).toBeNull();
    expect(items(card)[0]).toHaveTextContent("新事件 1");
  });

  it("先后到的两条各自计时", async () => {
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await push(services, [newEvent(1), ...EVENTS]);
    act(() => {
      services.clock.nowMs += 30_000;
      vi.advanceTimersByTime(30_000);
    });
    await push(services, [newEvent(2), newEvent(1), ...EVENTS]);
    expect(card.querySelectorAll(".is-fresh")).toHaveLength(2);
    act(() => {
      services.clock.nowMs += 30_000;
      vi.advanceTimersByTime(30_000);
    });
    expect([...card.querySelectorAll(".is-fresh")].map((li) => li.querySelector(".sev__title")?.textContent)).toEqual([
      "新事件 2@ 97,290",
    ]);
  });
});

describe("终端页 · 哨兵流 · 提示音开关", () => {
  it("默认关；打开时试听一声并记住偏好；之后「注意」及以上的新事件才响", async () => {
    const audio = stubAudioContext();
    const user = userEvent.setup();
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    const sound = within(card).getByRole("switch", { name: "提示音" });
    expect(sound).toHaveAttribute("aria-checked", "false");
    await push(services, [newEvent(1), ...EVENTS]);
    expect(audio.oscillators).toHaveLength(0);

    await user.click(sound);
    expect(sound).toHaveAttribute("aria-checked", "true");
    expect(audio.oscillators).toHaveLength(2);
    expect(storedPrefs()).toMatchObject({ sentinelSound: true, sentinelNotify: false });

    await push(services, [newEvent(2, { severity: "info" }), newEvent(1), ...EVENTS]);
    expect(audio.oscillators).toHaveLength(2);
    await push(services, [newEvent(3, { severity: "alert" }), newEvent(2), newEvent(1), ...EVENTS]);
    expect(audio.oscillators).toHaveLength(4);

    await user.click(sound);
    expect(sound).toHaveAttribute("aria-checked", "false");
    expect(storedPrefs()).toMatchObject({ sentinelSound: false });
    await push(services, [newEvent(4), newEvent(3), newEvent(2), newEvent(1), ...EVENTS]);
    expect(audio.oscillators).toHaveLength(4);
  });

  it("浏览器不支持时开关回落并提示", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    const sound = within(card).getByRole("switch", { name: "提示音" });
    await user.click(sound);
    expect(sound).toHaveAttribute("aria-checked", "false");
    expect(within(card).getByRole("status")).toHaveTextContent("不支持网页提示音");
    expect(storedPrefs()["sentinelSound"]).not.toBe(true);
  });

  it("上次会话里开着：这次第一次点击页面就解锁音频，随后的新事件能响", async () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelSound: true }));
    const audio = stubAudioContext({ state: "suspended" });
    const user = userEvent.setup();
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    expect(within(card).getByRole("switch", { name: "提示音" })).toHaveAttribute("aria-checked", "true");
    expect(audio.contexts).toHaveLength(0);
    await user.click(within(card).getByRole("radio", { name: "偏空" }));
    expect(audio.contexts).toHaveLength(1);
    expect(audio.contexts[0]!.resume).toHaveBeenCalledTimes(1);
    // 解锁本身不出声。
    expect(audio.oscillators).toHaveLength(0);
    await push(services, [newEvent(1), ...EVENTS]);
    expect(audio.oscillators).toHaveLength(2);
  });
});

describe("终端页 · 哨兵流 · 浏览器通知开关", () => {
  it("默认关，页面自己不请求权限；点开关时才请浏览器弹窗，允许后打开并弹出新事件", async () => {
    const api = stubNotification({ permission: "default", answer: "granted" });
    const user = userEvent.setup();
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    const notify = within(card).getByRole("switch", { name: "浏览器通知" });
    expect(notify).toHaveAttribute("aria-checked", "false");
    await push(services, [newEvent(1), ...EVENTS]);
    expect(api.requestPermission).not.toHaveBeenCalled();
    expect(api.shown).toHaveLength(0);

    await user.click(notify);
    expect(api.requestPermission).toHaveBeenCalledTimes(1);
    expect(notify).toHaveAttribute("aria-checked", "true");
    expect(storedPrefs()).toMatchObject({ sentinelNotify: true });
    // 打开时先弹一条样例，让用户当场看到弹得出来。
    expect(api.shown.map((note) => note.title)).toEqual(["通知已开启"]);

    await push(services, [newEvent(2, { lines: ["要点一"], context: "箱内" }), newEvent(1), ...EVENTS]);
    expect(api.shown).toHaveLength(2);
    expect(api.shown[1]).toMatchObject({
      title: "注意 · 新事件 2",
      body: "要点一\n箱内",
      tag: "sentinel:feed000000000002",
    });
    // 「提示」级别的事件只高亮，不弹通知。
    await push(services, [newEvent(3, { severity: "info" }), newEvent(2), newEvent(1), ...EVENTS]);
    expect(api.shown).toHaveLength(2);

    await user.click(notify);
    expect(notify).toHaveAttribute("aria-checked", "false");
    await push(services, [newEvent(4), newEvent(3), newEvent(2), newEvent(1), ...EVENTS]);
    expect(api.shown).toHaveLength(2);
    expect(api.requestPermission).toHaveBeenCalledTimes(1);
  });

  it("用户在弹窗里拒绝：开关回落并提示怎么改", async () => {
    const api = stubNotification({ permission: "default", answer: "denied" });
    const user = userEvent.setup();
    const { services } = await renderTerminal();
    const card = panel("哨兵");
    const notify = within(card).getByRole("switch", { name: "浏览器通知" });
    await user.click(notify);
    expect(notify).toHaveAttribute("aria-checked", "false");
    expect(within(card).getByRole("status")).toHaveTextContent("浏览器没有授予通知权限，开关已关闭");
    expect(storedPrefs()).toMatchObject({ sentinelNotify: false });
    await push(services, [newEvent(1), ...EVENTS]);
    expect(api.shown).toHaveLength(0);
    // 已经拒绝过：再点不会再弹窗（浏览器也不会再问），仍然提示。
    await user.click(notify);
    expect(api.requestPermission).toHaveBeenCalledTimes(1);
    expect(notify).toHaveAttribute("aria-checked", "false");
  });

  it("用户直接关掉授权弹窗（仍是 default）：按没有授权处理", async () => {
    stubNotification({ permission: "default" });
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    const notify = within(card).getByRole("switch", { name: "浏览器通知" });
    await user.click(notify);
    expect(notify).toHaveAttribute("aria-checked", "false");
    expect(within(card).getByRole("status")).toHaveTextContent("授权弹窗被关掉了");
  });

  it("浏览器不支持通知：开关回落并提示", async () => {
    const user = userEvent.setup();
    await renderTerminal();
    const card = panel("哨兵");
    const notify = within(card).getByRole("switch", { name: "浏览器通知" });
    await user.click(notify);
    expect(notify).toHaveAttribute("aria-checked", "false");
    expect(within(card).getByRole("status")).toHaveTextContent("不支持网页通知");
  });

  it("偏好里开着且权限还在：进页面就是开的，不再弹窗；权限被收回则按关显示", async () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelNotify: true }));
    const api = stubNotification({ permission: "granted" });
    const view = await renderTerminal();
    expect(within(panel("哨兵")).getByRole("switch", { name: "浏览器通知" })).toHaveAttribute("aria-checked", "true");
    await push(view.services, [newEvent(1), ...EVENTS]);
    expect(api.shown).toHaveLength(1);
    expect(api.requestPermission).not.toHaveBeenCalled();
    view.unmount();

    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelNotify: true }));
    const revoked = stubNotification({ permission: "denied" });
    const { services } = await renderTerminal();
    expect(within(panel("哨兵")).getByRole("switch", { name: "浏览器通知" })).toHaveAttribute("aria-checked", "false");
    await push(services, [newEvent(2), ...EVENTS]);
    expect(revoked.shown).toHaveLength(0);
  });

  it("一轮来了很多条：只弹前 3 条，其余合成一条汇总", async () => {
    const api = stubNotification({ permission: "granted" });
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, sentinelNotify: true }));
    const { services } = await renderTerminal();
    await push(services, [newEvent(5), newEvent(4), newEvent(3), newEvent(2), newEvent(1), ...EVENTS]);
    expect(api.shown.map((n) => n.title)).toEqual(["注意 · 新事件 5", "注意 · 新事件 4", "注意 · 新事件 3", "哨兵"]);
    expect(api.shown[3]!.body).toBe("另有 2 条新事件，回到终端页查看");
  });
});
