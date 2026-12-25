import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../../contract/index.ts";
import type { SignalRow, SqueezeBlock } from "../../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import { SignalsTab } from "./SignalsTab.tsx";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const block = squeezeFixture().payload;
const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload;

function show(source: SqueezeBlock = block, nowMs: number = FIXTURE_NOW_MS) {
  return renderWithApp(<SignalsTab block={source} />, { services: fakeServices({ nowMs }) });
}
const signalRow = (sym: string, stage: string) =>
  screen.getAllByTestId("signal-row").find((row) => row.textContent.includes(sym) && row.textContent.includes(stage))!;
/** 某条信号四个窗口各写了什么。 */
const windowsOf = (row: HTMLElement) => within(row).getAllByRole("cell").slice(-4).map((cell) => cell.textContent);
const withSignal = (patch: Partial<SignalRow>): SqueezeBlock => ({
  ...block,
  signals: [{ ...block.signals[0]!, ...patch }],
});

describe("信号列表 · 由哪个阶段进入", () => {
  it("写在阶段下面", () => {
    show();
    expect(signalRow("NIMB", "刚点火")).toHaveTextContent("由常规观察进入");
    expect(signalRow("PYRE", "主升暴拉")).toHaveTextContent("由刚点火进入");
  });

  it("没有记录的不写，悬停列全可能的原因：第一次见到、断档太久后重新出现、旧规则记下的", () => {
    show();
    const halo = signalRow("HALO", "洗盘观察");
    expect(halo).not.toHaveTextContent("进入");
    const { title } = within(halo).getByTitle(/没有记录进入之前的阶段/);
    for (const reason of ["第一次见到", "中断太久后重新出现", "旧规则记下的"]) expect(title).toContain(reason);
  });

  it("离开后又回到同一阶段：说「再次进入」，不写成由自己进入", () => {
    show(withSignal({ stage_code: "STEALTH", prev_stage_code: "STEALTH" }));
    const row = screen.getByTestId("signal-row");
    expect(row).toHaveTextContent("中断后再次进入");
    expect(row).not.toHaveTextContent("由隐蔽蓄力进入");
  });
});

describe("信号列表 · 归因窗口的三态", () => {
  it("未到期、无法回填分开写，各有说明", () => {
    show();
    expect(windowsOf(signalRow("NIMB", "刚点火")).slice(1)).toEqual(["未到期", "未到期", "未到期"]);
    const torq = signalRow("TORQ", "隐蔽蓄力");
    expect(windowsOf(torq).at(-1)).toBe("无法回填");
    expect(within(torq).getByTitle("超过期限仍没有完整的 K 线，不会再补")).toBeInTheDocument();
    expect(within(signalRow("NIMB", "刚点火")).getAllByTitle(/^\d\d-\d\d \d\d:\d\d 之后回填$/)).toHaveLength(3);
  });

  it("到期了还没有结果的才写待回填", () => {
    const outcomes = { "4h": null, "24h": null, "48h": null, "72h": null };
    show(withSignal({ triggered_ms: FIXTURE_NOW_MS - 30 * HOUR, outcomes, given_up_h: [] }));
    expect(windowsOf(screen.getByTestId("signal-row"))).toEqual(["待回填", "待回填", "未到期", "未到期"]);
  });

  it("旧快照不知道有没有放弃：到期没有结果时照写待回填，但不说「正在等」", () => {
    const outcomes = { "4h": null, "24h": null, "48h": null, "72h": null };
    const overdue = { triggered_ms: FIXTURE_NOW_MS - 5 * HOUR, outcomes };
    const first = show(withSignal({ ...overdue, given_up_h: [] }));
    expect(screen.getByText("待回填")).toHaveAttribute("title", "窗口已走完，正在等完整的 K 线");
    first.unmount();
    show({ ...legacy, signals: [{ ...legacy.signals[0]!, ...overdue }] });
    expect(screen.getByText("待回填")).toHaveAttribute("title", "窗口已走完，还没有结果；旧快照没有记录是否已放弃回填");
  });

  it("回放时按当时的时刻判断：当时还没到期的不会写成待回填", () => {
    const outcomes = { "4h": null, "24h": null, "48h": null, "72h": null };
    const triggered = FIXTURE_NOW_MS - 30 * DAY;
    show(withSignal({ triggered_ms: triggered, outcomes, given_up_h: [] }), triggered + HOUR);
    expect(windowsOf(screen.getByTestId("signal-row"))).toEqual(["未到期", "未到期", "未到期", "未到期"]);
  });
});

describe("信号列表 · 与同期基准比", () => {
  const result = { ret_pct: 4, mfe_pct: 6, mae_pct: -1, filled_ms: FIXTURE_NOW_MS };
  const none = { "24h": null, "48h": null, "72h": null };

  it("写比 BTC、比同所多还是少，悬停给出两者各自的涨跌", () => {
    show(withSignal({ outcomes: { "4h": { ...result, btc_ret_pct: 1.5, peers_ret_pct: 6 }, ...none } }));
    const row = screen.getByTestId("signal-row");
    expect(row).toHaveTextContent("比 BTC 多 2.50%");
    expect(row).toHaveTextContent("比同所少 2.00%");
    expect(within(row).getAllByTitle("同一窗口：BTC +1.50%，同所等权 +6.00%")).toHaveLength(2);
  });

  it("只取到一种时，另一种留空；都没有时明说没有，不当成 0", () => {
    const first = show(withSignal({ outcomes: { "4h": { ...result, btc_ret_pct: 4, peers_ret_pct: null }, ...none } }));
    expect(screen.getByTestId("signal-row")).toHaveTextContent("比 BTC 持平");
    expect(screen.getByTestId("signal-row")).toHaveTextContent("比同所 —");
    first.unmount();
    show(withSignal({ outcomes: { "4h": { ...result, btc_ret_pct: null, peers_ret_pct: null }, ...none } }));
    expect(screen.getByTestId("signal-row")).toHaveTextContent("同期基准 —");
    expect(screen.getByTestId("signal-row")).not.toHaveTextContent(/比 BTC|比同所/);
  });
});

describe("阶段事后表现", () => {
  const table = (days: number) => screen.getByRole("table", { name: `近 ${days} 日阶段表现` });
  const cells = (row: HTMLElement) => within(row).getAllByRole("cell").map((cell) => cell.textContent);

  it("默认看样本最多的长周期：四个窗口并排，胜率带区间与次数", () => {
    show();
    const headers = within(table(90)).getAllByRole("columnheader").map((cell) => cell.textContent);
    expect(headers).toEqual(["阶段", "信号数", "+4h", "+24h", "+48h", "+72h"]);
    const stealth = cells(within(table(90)).getByRole("row", { name: /隐蔽蓄力/ }));
    expect(stealth[0]).toBe("164");
    expect(stealth[2]).toContain("+1.39%");
    expect(stealth[2]).toContain("胜率 57%（49–65）");
    expect(stealth[2]).toContain("161 次");
  });

  it("样本不足的格只写次数，没有百分数也没有 0；低置信的标出来", () => {
    show();
    const [n, ...pumping] = cells(within(table(90)).getByRole("row", { name: /主升暴拉/ }));
    expect(n).toBe("23");
    expect(pumping).toEqual(["样本不足已回填 23 次", "样本不足已回填 22 次", "样本不足已回填 21 次", "样本不足已回填 20 次"]);
    expect(within(table(90)).getByRole("row", { name: /刚点火/ })).toHaveTextContent("低置信");
  });

  it("可以切到短周期", async () => {
    const user = userEvent.setup();
    show();
    await user.click(screen.getByRole("radio", { name: "近 7 日" }));
    expect(within(table(7)).getByRole("row", { name: /隐蔽蓄力/ })).toHaveTextContent("样本不足已回填 5 次");
    expect(screen.queryByRole("table", { name: "近 90 日阶段表现" })).not.toBeInTheDocument();
  });

  it("口径写明：做多视角、区间的算法、门槛、同期基准怎么算、规则版本", () => {
    show();
    const note = screen.getByText(/做多视角/, { selector: ".panel__note" });
    expect(note).toHaveTextContent("95% 区间");
    expect(note).toHaveTextContent("不满 30 次只写次数");
    expect(note).toHaveTextContent("减去同一批信号各自窗口里 BTC 永续、同所扫描范围等权的平均收益");
    expect(note).toHaveTextContent("v0.3");
  });

  it("每格写比同期多还是少；基准样本不满 30 次的说明不足，不写差值", () => {
    show();
    const stealth = cells(within(table(90)).getByRole("row", { name: /隐蔽蓄力/ }));
    expect(stealth[2]).toContain("比 BTC 多 1.08%");
    expect(stealth[2]).toContain("比同所多 2.03%");
    const ignite = cells(within(table(90)).getByRole("row", { name: /刚点火/ }));
    expect(ignite[2]).toContain("比 BTC 少 0.72%");
    expect(ignite[2]).toContain("比同所多 0.23%");

    const row = block.stage_perf.find((item) => item.stage_code === "STEALTH" && item.period_d === 90)!;
    const thin = { ...row, edges: [{ window_h: 4, n: 29, vs_btc_pct: null, vs_peers_pct: null }] };
    show({ ...block, stage_perf: [thin] });
    const [, h4, h24] = cells(within(screen.getAllByRole("table", { name: "近 90 日阶段表现" }).at(-1)!).getByRole("row", { name: /隐蔽蓄力/ }));
    expect(h4).toContain("同期基准 样本不足");
    expect(h24).toContain("同期基准 —");
  });

  it("上一版快照没有同期基准：如实说明，不写 0", () => {
    show(parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.1")).payload);
    for (const row of screen.getAllByTestId("signal-row")) expect(row).not.toHaveTextContent(/比 BTC|比同所/);
    expect(within(table(90)).getByRole("row", { name: /潜伏蓄势/ })).toHaveTextContent("同期基准 —");
    expect(table(90)).not.toHaveTextContent(/比 BTC|比同所/);
    expect(screen.getByText(/做多视角/, { selector: ".panel__note" })).toHaveTextContent("没有同期基准可比");
  });

  it("不是现行规则版本的行标出版本，现行的不标", () => {
    const pumping = block.stage_perf.find((row) => row.stage_code === "PUMPING" && row.period_d === 90)!;
    show({ ...block, stage_perf: [...block.stage_perf, { ...pumping, rule_version: "v0.1" }] });
    const rows = within(table(90)).getAllByRole("rowheader", { name: /主升暴拉/ });
    expect(rows.map((cell) => cell.textContent.includes("v0.1"))).toEqual([false, true]);
    expect(rows[0]).not.toHaveTextContent("v0.3");
  });

  it("周期里没有信号的阶段写明是哪版规则没有信号：升级后下方仍会列出旧规则的信号", () => {
    show({ ...block, stage_perf: block.stage_perf.filter((row) => row.stage_code !== "WASHOUT") });
    expect(within(table(90)).getByRole("row", { name: /洗盘观察/ })).toHaveTextContent("规则 v0.3 近 90 日没有信号");
  });

  it("旧快照：只有当时的 24 小时统计，信号照常列出；样本不足同样只写次数，不写百分数", () => {
    show(legacy);
    const stats = screen.getByRole("table", { name: "近 7 日阶段统计" });
    expect(within(stats).getAllByRole("row")).toHaveLength(6);
    expect(cells(within(stats).getByRole("row", { name: /点火/ }))).toEqual(["4", "1", "样本不足", "—", "—", "—"]);
    expect(within(stats).getAllByText("样本不足")).toHaveLength(4);
    expect(cells(within(stats).getByRole("row", { name: /观察/ }))).toEqual(["0", "0", "—", "—", "—", "—"]);
    expect(stats).not.toHaveTextContent("%");
    expect(screen.getByText(/旧快照只有 24 小时一个窗口/)).toHaveTextContent("不满 30 次只写次数");
    expect(screen.queryByRole("table", { name: /阶段表现/ })).not.toBeInTheDocument();
    expect(screen.getAllByTestId("signal-row")).toHaveLength(legacy.signals.length);
    expect(screen.queryByText("无法回填")).not.toBeInTheDocument();
  });

  it("旧快照：24h 样本够 30 次的阶段照常给出统计值", () => {
    const sampled = (n: number) =>
      legacy.stage_stats.map((row) => (row.stage_code === "STEALTH" ? { ...row, count: 60, sample_24h: n } : row));
    const stealth = () => cells(screen.getByRole("row", { name: /^潜伏蓄势 60/ }));
    const first = show({ ...legacy, stage_stats: sampled(29) });
    expect(stealth()).toEqual(["60", "29", "样本不足", "—", "—", "—"]);
    first.unmount();
    show({ ...legacy, stage_stats: sampled(30) });
    expect(stealth()).toEqual(["60", "30", "75.0%", "+4.01%", "+7.43%", "−3.32%"]);
  });

  it("一条记录都没有时只说暂无信号", () => {
    const zeros = block.stage_stats.map((row) => ({ ...row, count: 0, sample_24h: 0 }));
    show({ ...block, signals: [], stage_perf: [], stage_stats: zeros });
    expect(screen.getByText("暂无信号记录")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
