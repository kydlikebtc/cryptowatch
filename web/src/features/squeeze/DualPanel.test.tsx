import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../../contract/index.ts";
import type { SqueezeBlock } from "../../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { DualPanel } from "./DualPanel.tsx";

const block = squeezeFixture().payload;
const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload;

const show = (source: SqueezeBlock = block) => render(<DualPanel block={source} />);
const panel = () => screen.getByRole("region", { name: "双所比对" });
const gapOf = (row: HTMLElement) => within(row).getAllByRole("cell").at(-1)?.textContent;

describe("双所比对 · 价差", () => {
  it("每个配对的标的都写两所价差", () => {
    show();
    const lumo = screen.getAllByTestId("dual-row").find((row) => row.textContent.includes("LUMO"))!;
    expect(gapOf(lumo)).toBe("−0.08%");
    for (const header of screen.getAllByRole("columnheader", { name: "价差" })) {
      expect(header).toHaveAttribute("title", "按合约倍数换算后，OKX 价 ÷ 币安价 − 1");
    }
  });

  it("旧快照没有价差：写破折号，不写 0，也没有未配对一表", () => {
    show(legacy);
    for (const row of screen.getAllByTestId("dual-row")) expect(gapOf(row)).toBe("—");
    expect(screen.queryByTestId("unpaired-row")).not.toBeInTheDocument();
    expect(panel()).not.toHaveTextContent("未配对");
  });
});

describe("双所比对 · 费率", () => {
  const rowOf = (sym: string) => screen.getAllByTestId("dual-row").find((row) => row.textContent.includes(sym))!;
  const ratesOf = (row: HTMLElement) => [6, 12].map((index) => within(row).getAllByRole("cell")[index - 1]?.textContent);
  /** 改掉 LUMO 在某一所的结算周期。 */
  const withInterval = (exchange: "binance" | "okx", hours: number | null): SqueezeBlock => ({
    ...block,
    candidates: block.candidates.map((c) => (c.sym === "LUMO" && c.exchange === exchange ? { ...c, fr_int_h: hours } : c)),
  });

  it("后面写几小时一结，两所各写各的", () => {
    show(withInterval("okx", 2));
    const [binance, okx] = ratesOf(rowOf("LUMO"));
    expect(binance).toMatch(/%\/[148]h$/);
    expect(okx).toMatch(/%\/2h$/);
  });

  it("周期未知、或候选里没有这个合约：只写费率", () => {
    const first = show(withInterval("okx", null));
    expect(ratesOf(rowOf("LUMO"))[1]).toMatch(/%$/);
    first.unmount();
    show({ ...block, candidates: [] });
    for (const text of ratesOf(rowOf("LUMO"))) expect(text).toMatch(/%$/);
  });

  it("费率没取到：只写「—」，不单剩一个周期", () => {
    const dual = block.dual.map((row) => (row.sym === "LUMO" ? { ...row, okx: { ...row.okx, funding_pct: null }, funding_diff_pct: null } : row));
    show({ ...block, dual });
    expect(ratesOf(rowOf("LUMO"))[1]).toBe("—");
  });

  it("费率差的提示写明周期不同时不能直接比", () => {
    show();
    expect(screen.getByRole("columnheader", { name: "费率差" })).toHaveAttribute(
      "title",
      "币安单期费率 − OKX 单期费率（百分点），两所结算周期不同时不能直接比",
    );
  });
});

describe("双所比对 · 价格对不上的标的", () => {
  it("单独列出：两边合约与价格、价差、原因与门槛；不给共振标签", () => {
    show();
    const row = screen.getByTestId("unpaired-row");
    expect(row).toHaveTextContent("PYRE");
    expect(within(row).getByRole("link", { name: "PYREUSDT" })).toBeInTheDocument();
    expect(row).toHaveTextContent("0.009412");
    expect(row).toHaveTextContent("0.02231");
    expect(gapOf(row)).toBe("+137.04%");
    expect(row).not.toHaveTextContent(/共振|同步观察/);
    expect(panel()).toHaveTextContent("两所价差超过 5%，不当作同一个标的");
    expect(panel()).toHaveTextContent("充提暂停");
    expect(panel()).toHaveTextContent("5 个标的，另有 1 个未配对");
  });

  it("只有未配对的：不说「没有两所同时上榜」", () => {
    show({ ...block, dual: [] });
    expect(screen.getByText("本轮没有能配对的标的")).toBeInTheDocument();
    expect(screen.getByTestId("unpaired-row")).toBeInTheDocument();
  });

  it("一个都没有时照旧", () => {
    show({ ...block, dual: [], unpaired: [] });
    expect(screen.getByText("本轮没有两所同时上榜的标的")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
