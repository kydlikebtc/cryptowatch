import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { squeezeFixture } from "../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../test/render.tsx";
import { CrossTag, ExchangeTag, StageBadge } from "./badges.tsx";
import { ExtLink } from "./ExtLink.tsx";
import { Pct } from "./Num.tsx";
import { StateView } from "./StateView.tsx";
import { SignalsTab } from "../features/squeeze/SignalsTab.tsx";
import { FactorBar } from "../features/squeeze/FactorBar.tsx";
import { createLogger, resetLogger } from "../lib/logger.ts";

describe("ExtLink", () => {
  it("https 外链带安全属性", () => {
    render(<ExtLink href="https://www.okx.com/x">打开</ExtLink>);
    const link = screen.getByRole("link", { name: "打开" });
    expect(link).toHaveAttribute("href", "https://www.okx.com/x");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it.each(["javascript:alert(1)", "http://insecure.example", "not a url"])(
    "拒绝非 https 地址：%s",
    (href) => {
      render(<ExtLink href={href}>打开</ExtLink>);
      expect(screen.getByText("打开")).not.toHaveAttribute("href");
    },
  );
});

describe("徽标", () => {
  it("阶段徽标同时有记号与文字，不单靠颜色", () => {
    render(<StageBadge code="STEALTH" label="潜伏蓄势" />);
    const badge = screen.getByText("潜伏蓄势");
    expect(badge).toHaveClass("stage--STEALTH");
    expect(badge).toHaveTextContent("●潜伏蓄势");
  });

  it("交易所标签带全称提示；双所标签显示优先级", () => {
    render(
      <>
        <ExchangeTag exchange="binance" />
        <CrossTag tag="双所强共振" prio={4} />
      </>,
    );
    expect(screen.getByTitle("币安")).toHaveTextContent("BN");
    expect(screen.getByText("双所强共振")).toHaveTextContent("P4");
  });

  it("Pct 按正负着色，plain 时不着色", () => {
    render(
      <>
        <Pct value={1.2} />
        <Pct value={-3} />
        <Pct value={null} />
        <Pct value={55} plain signed={false} digits={1} />
      </>,
    );
    expect(screen.getByText("+1.20%")).toHaveClass("tone-up");
    expect(screen.getByText("−3.00%")).toHaveClass("tone-down");
    expect(screen.getByText("—")).toHaveClass("tone-na");
    expect(screen.getByText("55.0%")).toHaveClass("tone-flat");
  });
});

describe("StateView", () => {
  it("出错用 alert，其余用 status；加载中标记 aria-busy", () => {
    const { rerender } = render(<StateView kind="error" title="坏了" detail="原因" />);
    expect(screen.getByRole("alert")).toHaveTextContent("坏了原因");
    rerender(<StateView kind="loading" title="加载中" />);
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
  });
});

describe("FactorBar", () => {
  const { rules, candidates } = squeezeFixture().payload;

  it("合计超过上限时按比例压缩，不会画出界", () => {
    const zeph = candidates[0]!;
    const { container } = render(
      <FactorBar scores={zeph.factor_scores} factors={rules.factors} cap={rules.score_cap} />,
    );
    const segments = [...container.querySelectorAll(".fbar__seg")];
    expect(segments).toHaveLength(6);
    const total = segments.reduce((sum, el) => sum + Number(el.getAttribute("width")), 0);
    expect(total).toBeCloseTo(100, 5);
    expect(screen.getByRole("img")).toHaveAccessibleName(/盘面结构 32 · 中小盘换手 10/);
  });

  it("合计未超上限时按原值画", () => {
    const scores = { f1: 10, f2: 0, f3: 6, f4: 0, f5: 0, f6: 4 };
    const { container } = render(<FactorBar scores={scores} factors={rules.factors} cap={100} />);
    const widths = [...container.querySelectorAll(".fbar__seg")].map((el) => el.getAttribute("width"));
    expect(widths).toEqual(["10", "0", "6", "0", "0", "4"]);
  });
});

describe("SignalsTab 分页", () => {
  it("超过一页时先显示前 50 条，可展开全部", async () => {
    const user = userEvent.setup();
    const block = squeezeFixture().payload;
    const template = block.signals[0]!;
    const signals = Array.from({ length: 60 }, (_, i) => ({ ...template, id: `sig-${i}` }));
    renderWithApp(<SignalsTab block={{ ...block, signals }} />, { services: fakeServices() });
    expect(screen.getAllByTestId("signal-row")).toHaveLength(50);
    await user.click(screen.getByRole("button", { name: "显示全部 60 条" }));
    expect(screen.getAllByTestId("signal-row")).toHaveLength(60);
    expect(screen.queryByRole("button", { name: /显示全部/ })).not.toBeInTheDocument();
  });
});

describe("logger 默认输出", () => {
  it("按级别写到对应的 console 方法，内容是一行 JSON", () => {
    resetLogger();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const info = vi.spyOn(console, "info").mockImplementation(() => undefined);
    const debug = vi.spyOn(console, "debug").mockImplementation(() => undefined);
    const log = createLogger("t");
    log.debug("d");
    log.info("i");
    log.warn("w", { a: 1 });
    log.error("e");
    expect(debug).toHaveBeenCalledTimes(1);
    expect(info).toHaveBeenCalledTimes(1);
    expect(error).toHaveBeenCalledTimes(1);
    expect(JSON.parse(warn.mock.calls[0]![0] as string)).toMatchObject({
      level: "warn",
      logger: "t",
      event: "w",
      ctx: { a: 1 },
    });
  });
});
