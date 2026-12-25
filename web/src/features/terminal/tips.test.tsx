import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { panel, renderTerminal } from "../../test/terminal.tsx";

/** 终端页上的说明：桌面悬停（外层的 title）与点按（InfoTip）是同一段文字，两样都不能少。 */
describe("终端页 · 点按看说明", () => {
  it("关键指标：带悬停说明的每一格，标签都点得开，文字相同", async () => {
    await renderTerminal();
    const cells = within(screen.getByRole("region", { name: "关键指标" })).getAllByRole("group");
    const hinted = cells.filter((cell) => cell.hasAttribute("title"));
    expect(hinted.length).toBeGreaterThanOrEqual(3);
    for (const cell of hinted) {
      const label = cell.querySelector<HTMLElement>(".kpi__label .tip");
      expect(label, cell.textContent).toHaveAttribute("aria-description", cell.title);
    }
  });

  it.each(["资金费率", "期权 · Deribit"])("%s的表头：悬停与点按是同一段文字", async (name) => {
    await renderTerminal();
    const heads = [...panel(name).querySelectorAll<HTMLElement>("thead th[title]")];
    expect(heads.length).toBeGreaterThan(0);
    for (const head of heads) expect(head.querySelector(".tip")).toHaveAttribute("aria-description", head.title);
  });
});
