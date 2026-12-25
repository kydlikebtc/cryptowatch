import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { SentinelStatsBlock } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeOptions } from "../../test/render.tsx";
import { SentinelStatsBadge } from "./SentinelStatsBadge.tsx";
import { SentinelStatsHost } from "./SentinelStatsHost.tsx";
import type { StatsKey } from "./statsModel.ts";

const envelope = blockFixture("sentinel_stats");
const SPIKE: StatsKey = { rule_id: "price_spike", rule_version: "sentinel-rules-v2", dir: -1, severity: "warn" };
const BREAKOUT: StatsKey = { ...SPIKE, rule_id: "box_breakout", dir: 1 };
const DIVERGENCE: StatsKey = { ...SPIKE, rule_id: "cvd_divergence" };
const SMART: StatsKey = {
  rule_id: "hl_smart_move",
  rule_version: "chain-sentinel-rules-v3",
  dir: -1,
  severity: "warn",
};
const PHASE: StatsKey = { ...SPIKE, rule_id: "wave_phase", dir: 0, severity: "info" };

interface Setup {
  readonly nowMs?: number;
  readonly services?: FakeOptions;
}

/** 渲染一个徽标；行情与链上两份统计先拉好（页面订阅了它们之后的样子）。 */
async function renderBadge(event: StatsKey, { nowMs = FIXTURE_NOW_MS, services: options = {} }: Setup = {}) {
  const services = fakeServices(options);
  await act(async () => {
    await services.blockStore.refresh("sentinel_stats");
    await services.blockStore.refresh("chain_sentinel_stats");
  });
  const view = renderWithApp(
    <SentinelStatsHost nowMs={nowMs}>
      <div data-testid="host">
        <SentinelStatsBadge event={event} nowMs={nowMs} />
      </div>
    </SentinelStatsHost>,
    { services },
  );
  return { ...view, services };
}

function withPayload(patch: Partial<SentinelStatsBlock>): FakeOptions {
  return { sentinel_stats: { ...envelope, payload: { ...envelope.payload, ...patch } } };
}

async function openDrawer(event: StatsKey, setup: Setup = {}) {
  const user = userEvent.setup();
  const view = await renderBadge(event, setup);
  const badge = within(screen.getByTestId("host")).getByRole("button");
  await user.click(badge);
  return { ...view, user, badge, dialog: screen.getByRole("dialog", { name: "哨兵体检" }) };
}

describe("哨兵徽标", () => {
  it("样本不足与低置信各有各的文案与样式", async () => {
    const first = await renderBadge(BREAKOUT);
    const thin = screen.getByRole("button", { name: "近 30 日 n=12 · 样本不足" });
    expect(thin).toHaveClass("sbadge--insufficient");
    first.unmount();
    await renderBadge(SPIKE);
    expect(screen.getByRole("button")).toHaveTextContent("近 30 日 n=64 · 24h 顺向 58%（区间 42–72）· 低置信");
  });

  it("取不到就什么都不渲染：别的服务的事件、旧规则版本、块还没订阅或没有数据", async () => {
    const other = await renderBadge({ ...SPIKE, rule_id: "whale_open", rule_version: "chain-sentinel-v1" });
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
    other.unmount();
    const none = await renderBadge(SPIKE, { services: { sentinel_stats: null } });
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
    none.unmount();
    renderWithApp(
      <SentinelStatsHost nowMs={FIXTURE_NOW_MS}>
        <div data-testid="host">
          <SentinelStatsBadge event={SPIKE} nowMs={FIXTURE_NOW_MS} />
        </div>
      </SentinelStatsHost>,
    );
    expect(screen.getByTestId("host")).toBeEmptyDOMElement();
  });

  it("块延迟 / 过期时徽标上就看得到", async () => {
    const at = (minutes: number) => ({ nowMs: envelope.generated_ms + minutes * 60_000 });
    const delayed = await renderBadge(SPIKE, at(30));
    expect(screen.getByRole("button")).toHaveTextContent("数据延迟");
    delayed.unmount();
    const stale = await renderBadge(SPIKE, at(50));
    expect(screen.getByRole("button")).toHaveTextContent("数据过期");
    // 刚回到页面、旧数据还在对账：先不下「过期」的结论。
    act(() => {
      void stale.services.blockStore.refresh("sentinel_stats", { resume: true });
    });
    expect(screen.getByRole("button")).not.toHaveTextContent("数据过期");
    await act(async () => {
      await stale.services.blockStore.refresh("sentinel_stats");
    });
    expect(screen.getByRole("button")).toHaveTextContent("数据过期");
  });
});

describe("哨兵体检抽屉", () => {
  it("线上与回放分两栏各自标注；回放写明是样本内", async () => {
    const { dialog } = await openDrawer(DIVERGENCE);
    expect(dialog).toHaveTextContent("cvd_divergence");
    expect(dialog).toHaveTextContent("sentinel-rules-v2");
    const live = within(dialog).getByRole("region", { name: "线上" });
    const replay = within(dialog).getByRole("region", { name: "回放" });
    expect(live).toHaveTextContent("n=1");
    expect(within(live).getByRole("table")).toHaveTextContent("样本不足");
    expect(replay).toHaveTextContent("样本内");
    expect(replay).toHaveTextContent("近 30 日没有回放样本");
    expect(within(replay).queryByRole("table")).toBeNull();
  });

  it("切到「全部」：两栏与基准一起换周期", async () => {
    const { dialog, user } = await openDrawer(BREAKOUT);
    expect(within(dialog).getByRole("radio", { name: "近 30 日" })).toBeChecked();
    expect(within(dialog).getByRole("table", { name: "同期基准" })).toHaveTextContent("180");
    await user.click(within(dialog).getByRole("radio", { name: "全部" }));
    expect(within(dialog).getByRole("region", { name: "线上" })).toHaveTextContent("n=34");
    const replay = within(dialog).getByRole("region", { name: "回放" });
    expect(replay).toHaveTextContent("n=139");
    expect(within(replay).getByRole("row", { name: /顺向占比/ })).toHaveTextContent("58%");
    expect(within(dialog).getByRole("table", { name: "同期基准" })).toHaveTextContent("378");
  });

  it("回放有自己那段历史的基准：单独一张表，只在有回放样本的周期出现", async () => {
    const { dialog, user } = await openDrawer(BREAKOUT);
    expect(within(dialog).queryByRole("table", { name: "回放同期基准" })).toBeNull();
    await user.click(within(dialog).getByRole("radio", { name: "全部" }));
    expect(within(dialog).getByRole("table", { name: "回放同期基准" })).toHaveTextContent("4,386");
    expect(within(dialog).getByRole("table", { name: "同期基准" })).not.toHaveTextContent("4,386");
    const replay = within(dialog).getByRole("region", { name: "回放" });
    expect(within(replay).getByRole("row", { name: /相对同期基准/ })).toHaveTextContent(/[+−]\d/);
    expect(dialog).toHaveTextContent("线上与回放各减自己那段历史的");
  });

  it("没有回放基准的快照：抽屉只有线上那张基准表", async () => {
    const baseline = envelope.payload.baseline.filter((row) => row.source === "live");
    const { dialog, user } = await openDrawer(BREAKOUT, { services: withPayload({ baseline }) });
    await user.click(within(dialog).getByRole("radio", { name: "全部" }));
    expect(within(dialog).getByRole("table", { name: "同期基准" })).toHaveTextContent("378");
    expect(within(dialog).queryByRole("table", { name: "回放同期基准" })).toBeNull();
  });

  it("表头是四个窗口；无方向的规则说明不算胜率", async () => {
    const { dialog } = await openDrawer(PHASE);
    const table = within(within(dialog).getByRole("region", { name: "线上" })).getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual([
      "窗口", "1 小时", "4 小时", "24 小时", "72 小时",
    ]);
    expect(dialog).toHaveTextContent("这类事件没有方向，不统计顺向占比与顺向收益");
    expect(within(table).queryByRole("row", { name: /顺向/ })).toBeNull();
  });

  it("只有历史样本时，徽标如实说明，点开直接看全部", async () => {
    const rows = envelope.payload.rows.filter((row) => row.period === "all");
    const { dialog, badge } = await openDrawer(SPIKE, { services: withPayload({ rows }) });
    expect(badge).toHaveTextContent("近 30 日没有线上样本");
    expect(within(dialog).getByRole("radio", { name: "全部" })).toBeChecked();
    expect(within(dialog).getByRole("region", { name: "线上" })).toHaveTextContent("n=168");
  });

  it("口径写明规则版本，措辞是历史统计：不出现预测、准确率、保证一类说法", async () => {
    const { dialog } = await openDrawer(SPIKE);
    expect(dialog).toHaveTextContent("自定基线（outcomes-v1）");
    expect(dialog).toHaveTextContent("历史统计");
    expect(dialog.textContent).not.toMatch(/预测|准确率|保证/);
  });

  it("回放没有同期基准时说明为什么留空；给了就不说", async () => {
    const note = "没有同期基准";
    const given = await openDrawer(BREAKOUT);
    await given.user.click(within(given.dialog).getByRole("radio", { name: "全部" }));
    expect(given.dialog).not.toHaveTextContent(note);
    given.unmount();
    const rows = envelope.payload.rows.map((row) =>
      row.source === "replay" ? { ...row, by_window: row.by_window.map((w) => ({ ...w, edge_pct: null })) } : row,
    );
    const { dialog, user } = await openDrawer(BREAKOUT, { services: withPayload({ rows }) });
    await user.click(within(dialog).getByRole("radio", { name: "全部" }));
    expect(within(dialog).getByRole("region", { name: "回放" })).toHaveTextContent(note);
    expect(within(dialog).getByRole("region", { name: "线上" })).not.toHaveTextContent(note);
  });

  it("说明写清从哪儿算起：收益从触发价算，最大有利 / 不利才从之后的 K 线看；基准同样有门槛", async () => {
    const { dialog } = await openDrawer(SPIKE);
    const note = dialog.querySelector(".panel__note");
    expect(note).toHaveTextContent("收益从触发时的价格算到窗口末的收盘价");
    expect(note).toHaveTextContent("最大有利、最大不利从触发后第一根完整的 15 分钟 K 线看起");
    expect(note).toHaveTextContent("基准不满 30 个时点只显示个数，「相对同期基准」也不给");
    expect(note).not.toHaveTextContent("从触发后第一根完整的 15 分钟 K 线算起");
  });

  it("线上基准刚从头攒：抽屉里相对同期基准留空，不说成没有基准", async () => {
    const baseline = envelope.payload.baseline.map((row) => (row.source === "live" ? { ...row, n: 5 } : row));
    const { dialog } = await openDrawer(SPIKE, { services: withPayload({ baseline }) });
    const live = within(dialog).getByRole("region", { name: "线上" });
    const edge = within(live).getByRole("row", { name: /相对同期基准/ });
    expect(within(edge).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["—", "—", "—", "—"]);
    expect(live).not.toHaveTextContent("没有同期基准");
  });

  it("口径小字里中文之间没有多余的空格", async () => {
    const { dialog } = await openDrawer(SPIKE);
    expect(dialog.querySelector(".panel__note")?.textContent).not.toMatch(/[。，」] /);
  });

  it("数据过期时抽屉里也说明", async () => {
    const { dialog } = await openDrawer(SPIKE, { nowMs: envelope.generated_ms + 50 * 60_000 });
    expect(within(dialog).getByRole("status")).toHaveTextContent("数据过期");
  });

  it("按 Esc 关闭，焦点回到徽标", async () => {
    const { user, badge } = await openDrawer(SPIKE);
    expect(badge).toHaveAttribute("aria-haspopup", "dialog");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(badge).toHaveFocus();
  });
});

describe("链上侧的统计", () => {
  const chain = blockFixture("chain_sentinel_stats");

  it("抽屉用链上那一份自己的基准，不拿行情侧的顶替", async () => {
    const baseline = chain.payload.baseline.map((row) => ({ ...row, n: 177 }));
    const { dialog } = await openDrawer(SMART, {
      services: { chain_sentinel_stats: { ...chain, payload: { ...chain.payload, baseline } } },
    });
    expect(dialog).toHaveTextContent("chain-sentinel-rules-v3");
    expect(within(dialog).getByRole("region", { name: "线上" })).toHaveTextContent("n=41");
    expect(within(dialog).getByRole("table", { name: "同期基准" })).toHaveTextContent("177");
  });

  it("新旧各按自己那一份判断：链上那份停更，行情侧的徽标不受影响", async () => {
    const old = { ...chain, generated_ms: chain.generated_ms - 5 * 3_600_000 };
    const services = { chain_sentinel_stats: old };
    const smart = await renderBadge(SMART, { services });
    expect(screen.getByRole("button")).toHaveTextContent("数据过期");
    smart.unmount();
    await renderBadge(SPIKE, { services });
    expect(screen.getByRole("button")).not.toHaveTextContent("数据过期");
  });
});
