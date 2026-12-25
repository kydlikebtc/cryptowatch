import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { GexPoint } from "../../contract/index.ts";
import { GexChartView } from "./GexChartView.tsx";

/** 行权价从 40K 起每 5K 一档；正负交替。 */
const profile = (count: number): readonly GexPoint[] =>
  Array.from({ length: count }, (_, index) => ({
    strike: 40_000 + index * 5_000,
    gex_m: index % 2 === 0 ? 12 : -8,
  }));

const ticks = (): readonly Element[] => [...screen.getByRole("img").querySelectorAll(".gex__tick")];

describe("GexChartView", () => {
  it("首尾刻度朝图内对齐，不会被画布边缘切掉", () => {
    render(<GexChartView profile={profile(60)} gammaFlip={47_000} price={49_000} />);
    const all = ticks();
    expect(all.length).toBeGreaterThan(2);
    expect(all[0]).toHaveAttribute("text-anchor", "start");
    expect(all.at(-1)).toHaveAttribute("text-anchor", "end");
    expect(all.at(-1)).toHaveTextContent("335K");
    for (const tick of all.slice(1, -1)) expect(tick).toHaveAttribute("text-anchor", "middle");
  });

  it("柱子够宽时首尾刻度离边缘足够远，仍与柱子居中", () => {
    render(<GexChartView profile={profile(5)} gammaFlip={null} price={null} />);
    for (const tick of ticks()) expect(tick).toHaveAttribute("text-anchor", "middle");
  });

  it("没有数据时写明原因，不画空坐标轴", () => {
    render(<GexChartView profile={[]} gammaFlip={null} price={null} />);
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("暂无按行权价的 GEX 数据")).toBeInTheDocument();
  });
});
