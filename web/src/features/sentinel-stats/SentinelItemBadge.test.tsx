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
    const { services } = await renderTerminal({ chain_sentinels: null });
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

  it("链上侧的事件用链上服务自己的统计；没有对应行的不贴徽标", async () => {
    await renderTerminal({ sentinels: null });
    const events = blockFixture("chain_sentinels").payload.events;
    const rows = ruleRows(panel("哨兵"));
    const at = (rule: string, dir: number) =>
      rows[events.findIndex((event) => event.rule_id === rule && event.dir === dir)];
    expect(at("hl_smart_move", -1)).toMatch(/^hl_smart_move近 30 日 n=41 · /);
    // 同一条规则的另一个方向没有样本：不能把空头的数字贴给多头。
    expect(at("hl_smart_move", 1)).toBe("hl_smart_move");
    expect(at("hl_liq_magnet", 1)).toBe("hl_liq_magnet");
  });

  it("两侧排在同一条流里时各用各的统计", async () => {
    await renderTerminal();
    const rows = ruleRows(panel("哨兵"));
    expect(rows.some((row) => row?.startsWith("price_spike近 30 日 n=64"))).toBe(true);
    expect(rows.some((row) => row?.startsWith("hl_smart_move近 30 日 n=41"))).toBe(true);
  });

  it("只有链上那份统计暂缺：链上事件没有徽标，行情侧照常", async () => {
    await renderTerminal({ chain_sentinel_stats: null });
    const rows = ruleRows(panel("哨兵"));
    expect(rows.some((row) => row?.startsWith("price_spike近 30 日"))).toBe(true);
    expect(rows).toContain("hl_smart_move");
    expect(rows.some((row) => row?.startsWith("hl_smart_move近 30 日"))).toBe(false);
  });

  it("统计块没有数据时，哨兵流照常显示、没有徽标", async () => {
    const { services } = await renderTerminal({ sentinel_stats: null, chain_sentinels: null });
    await act(async () => {
      await services.blockStore.refresh("sentinel_stats");
    });
    expect(ruleRows(panel("哨兵"))[0]).toBe("box_breakout");
  });
});
