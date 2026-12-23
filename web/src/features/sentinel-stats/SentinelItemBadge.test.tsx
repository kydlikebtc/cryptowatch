import { act, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { blockFixture } from "../../test/fixtures.ts";
import { panel, renderTerminal } from "../../test/terminal.tsx";

/** 哨兵流里每条事件的「规则」一行，按出现顺序。 */
function ruleRows(card: HTMLElement): (string | null)[] {
  return within(card)
    .getAllByTestId("sentinel-item")
    .map((item) => item.querySelector(".sev__rule dd")?.textContent ?? null);
}

describe("哨兵流 · 规则旁的历史统计徽标", () => {
  it("有统计的事件带徽标，没有的保持原样；不会把别的方向的数字贴上来", async () => {
    const { services } = await renderTerminal();
    await act(async () => {
      await services.blockStore.refresh("sentinel_stats");
    });
    const events = blockFixture("sentinels").payload.events;
    const rows = ruleRows(panel("哨兵"));
    const at = (rule: string) => rows[events.findIndex((event) => event.rule_id === rule)];
    expect(at("box_breakout")).toBe("box_breakout近 30 日 n=12 · 样本不足");
    expect(at("price_spike")).toBe("price_spike近 30 日 n=64 · 24h 顺向 58%（区间 42–72）· 低置信");
    expect(at("cvd_divergence")).toBe("cvd_divergence近 30 日 n=1 · 样本不足");
    expect(at("wave_phase")).toMatch(/^wave_phase近 30 日 n=47 .*平均涨跌幅 1\.86%/);
    expect(at("liq_burst")).toBe("liq_burst");
    expect(at("data_health")).toBe("data_health");
  });

  it("统计块没有数据时，哨兵流照常显示、没有徽标", async () => {
    const { services } = await renderTerminal({ sentinel_stats: null });
    await act(async () => {
      await services.blockStore.refresh("sentinel_stats");
    });
    expect(ruleRows(panel("哨兵"))[0]).toBe("box_breakout");
  });
});
