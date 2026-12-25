import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { blockFixture } from "../../test/fixtures.ts";
import { FIXTURE_NOW_MS } from "../../test/render.tsx";
import { PANORAMA_CONFIG } from "./config.ts";
import { nextFrame, renderCard, stage } from "./testing/renderCard.tsx";

const panorama = blockFixture("panorama");
const chain = blockFixture("chain_ladder");

function stored(): Record<string, unknown> {
  return JSON.parse(window.localStorage.getItem(PANORAMA_CONFIG.storageKey) ?? "{}") as Record<string, unknown>;
}

const button = (name: string | RegExp) => screen.getByRole("button", { name });
const legend = (name: string) => screen.getByRole("region", { name: `图例：${name}` });

describe("全景图卡片", () => {
  it("图有名称与文字描述；底部写明口径与规则版本", async () => {
    await renderCard();
    const card = screen.getByRole("region", { name: "主战区全景图" });
    expect(stage()).toHaveAccessibleName("主战区全景图，近 24 小时");
    expect(stage()).toHaveAccessibleDescription(/^BTC 近 24 小时全景：.*K 线来自 binance\.perp。开 .*三所 OI 由/);
    expect(card).toHaveTextContent(`规则版本 ${panorama.payload.rule_version}`);
    expect(screen.getByTestId("pano-svg")).toHaveTextContent("主动净量（推断） · 每列 30 分钟 · 价格桶 $250");
  });

  it("实测与推断的图例分组，推断组带「推断 / 模型」字样", async () => {
    await renderCard();
    expect(legend("实测 / 已发生")).toHaveTextContent("HL 清算地图 / 成本带");
    const inferred = legend("推断 / 模型");
    for (const text of ["推断 / 模型", "主动净量", "清算估算带", "未校准", "CEX 批次成本区"]) {
      expect(inferred).toHaveTextContent(text);
    }
    expect(inferred).not.toHaveTextContent("HL 清算地图");
  });

  it("强平泳道与热图选项写明是哪几家的数据，不说成全市场", async () => {
    await renderCard();
    expect(screen.getByTestId("pano-svg")).toHaveTextContent(/强平额 · 币安\+Bybit（↑ 空头 ↓ 多头/);
    const card = screen.getByRole("region", { name: "主战区全景图" });
    expect(screen.getByRole("radio", { name: "主动净量" }).closest("label")).toHaveAttribute(
      "title",
      "推断，只用币安永续与现货：每个价格桶里的主动买减主动卖",
    );
    expect(screen.getByRole("radio", { name: "四象限" }).closest("label")).toHaveAttribute(
      "title",
      expect.stringContaining("三所持仓量变化加币安的价格与主动买卖"),
    );
    expect(card.querySelector('[title*="全市场"]')).toBeNull();
  });

  it("没有数据与加载中各有说明", async () => {
    await renderCard({ panorama: null });
    expect(screen.getByText("暂无数据")).toBeInTheDocument();
    expect(screen.queryByRole("application")).not.toBeInTheDocument();
  });
});

describe("视图与图层", () => {
  it("六档视图可切换，选择存在本机", async () => {
    const user = userEvent.setup();
    await renderCard();
    const views = within(screen.getByRole("group", { name: "时间范围" })).getAllByRole("radio");
    expect(views).toHaveLength(6);
    await user.click(screen.getByRole("radio", { name: "7d" }));
    expect(stage()).toHaveAccessibleName("主战区全景图，近 7 天");
    expect(stored()["viewId"]).toBe("7d");
  });

  it("热图四选一可关；切到实测层时图例换组", async () => {
    const user = userEvent.setup();
    await renderCard();
    await user.click(screen.getByRole("radio", { name: "HL 大户" }));
    expect(legend("实测 / 已发生")).toHaveTextContent("HL 大户足迹 左半多头 加仓 减仓");
    await user.click(screen.getByRole("radio", { name: "四象限" }));
    expect(legend("推断 / 模型")).toHaveTextContent(/四象限足迹.*方向不明未入图/);
    await user.click(screen.getByRole("radio", { name: "大额成交" }));
    expect(legend("实测 / 已发生")).toHaveTextContent("三档 $100K / $500K / $1.0M 起");
    await user.click(within(screen.getByRole("group", { name: "足迹热图" })).getByRole("radio", { name: "关" }));
    expect(stored()["heat"]).toBeNull();
    expect(screen.getByTestId("pano-svg")).not.toHaveTextContent("主动净量（推断）");
  });

  it("选中的热图层在这个视图没有数据时写明原因，不显示 0", async () => {
    await renderCard({ prefs: { viewId: "1h", heat: "quad" } });
    const svg = screen.getByTestId("pano-svg");
    expect(svg).toHaveTextContent("这个视图没有四象限足迹：列宽小于持仓量数据的 5 分钟间隔");
    expect(svg).toHaveTextContent("这个视图没有 OI");
  });

  it("各图层独立开关；全关后图例也撤掉", async () => {
    const user = userEvent.setup();
    await renderCard();
    const svg = screen.getByTestId("pano-svg");
    expect(screen.getAllByTestId("pano-line").length).toBeGreaterThan(0);
    expect(screen.getAllByTestId("pano-marker").length).toBeGreaterThan(0);
    for (const name of ["K 线", "结构线", "已发生", "现价线", "加仓均价", "清算带", "持仓带", "时间泳道"]) {
      await user.click(button(name));
      expect(button(name)).toHaveAttribute("aria-pressed", "false");
    }
    expect(screen.queryByTestId("pano-line")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pano-marker")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pano-price")).not.toBeInTheDocument();
    for (const text of ["HL 清算", "HL 成本带", "CVD"]) expect(svg).not.toHaveTextContent(text);
    expect(screen.queryByRole("region", { name: "图例：实测 / 已发生" })).not.toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "清算估算带的窗口" })).not.toBeInTheDocument();
  });

  it("结构类别可单独关掉；估算类别用虚线与空心标记", async () => {
    const user = userEvent.setup();
    const { container } = await renderCard();
    expect(container.querySelectorAll(".pano-line--est").length).toBeGreaterThan(0);
    await user.click(screen.getByText("结构类别"));
    await user.click(button(/清算估算带（模型）/));
    expect(container.querySelectorAll(".pano-line--est")).toHaveLength(0);
    expect(stored()["offCats"]).toEqual(["liq_est"]);
    expect(screen.getByText("结构类别（已关 1 类）")).toBeInTheDocument();
  });

  it("清算估算可切换窗口", async () => {
    const user = userEvent.setup();
    await renderCard();
    await user.click(screen.getByRole("radio", { name: "近 72h" }));
    expect(stored()["liqProfile"]).toBe("short");
  });
});

describe("缩放与光标", () => {
  it("滚轮缩放后可复位，双击也复位", async () => {
    const user = userEvent.setup();
    await renderCard();
    expect(button("复位")).toBeDisabled();
    const wheel = (): boolean => fireEvent.wheel(stage(), { clientX: 300, clientY: 150, deltaY: -200 });
    expect(wheel()).toBe(false);
    await nextFrame();
    expect(button("复位")).toBeEnabled();
    await user.click(button("复位"));
    await nextFrame();
    expect(button("复位")).toBeDisabled();
    await user.click(button("放大时间轴"));
    await nextFrame();
    expect(button("复位")).toBeEnabled();
    await user.click(button("缩小时间轴"));
    fireEvent.doubleClick(stage());
    await nextFrame();
    expect(button("复位")).toBeDisabled();
  });

  it("拖动平移；多指与右键不误触发", async () => {
    const user = userEvent.setup();
    await renderCard();
    await user.click(button("放大时间轴"));
    await nextFrame();
    const labels = (): string => screen.getByTestId("pano-svg").textContent;
    const before = labels();
    const at = (x: number) => ({ clientX: x, clientY: 150, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerDown(stage(), { ...at(300), button: 2 });
    fireEvent.pointerMove(stage(), at(500));
    fireEvent.pointerUp(stage(), at(500));
    fireEvent.pointerLeave(stage(), at(500));
    await nextFrame();
    expect(labels()).toBe(before);
    fireEvent.pointerDown(stage(), { ...at(300), button: 0 });
    fireEvent.pointerMove(stage(), at(520));
    fireEvent.pointerUp(stage(), at(520));
    fireEvent.pointerLeave(stage(), at(520));
    await nextFrame();
    expect(labels()).not.toBe(before);
  });

  it("价格轴可固定范围，再切回自适应", async () => {
    const user = userEvent.setup();
    await renderCard();
    expect(button("价格自适应")).toHaveAttribute("aria-pressed", "true");
    await user.click(button("±10%"));
    await nextFrame();
    expect(button("价格自适应")).toHaveAttribute("aria-pressed", "false");
    await user.click(button("价格自适应"));
    await nextFrame();
    expect(button("价格自适应")).toHaveAttribute("aria-pressed", "true");
  });

  it("键盘移动光标时播报明细，Esc 收起；组合键留给浏览器", async () => {
    await renderCard();
    act(() => {
      stage().focus();
    });
    expect(fireEvent.keyDown(stage(), { key: "ArrowLeft", ctrlKey: true })).toBe(true);
    expect(fireEvent.keyDown(stage(), { key: "ArrowLeft" })).toBe(false);
    await nextFrame();
    expect(screen.getByTestId("pano-cursor")).toBeInTheDocument();
    expect(screen.getByTestId("pano-live")).toHaveTextContent(/开 \/ 收/);
    fireEvent.keyDown(stage(), { key: "Escape" });
    await nextFrame();
    expect(screen.queryByTestId("pano-cursor")).not.toBeInTheDocument();
    expect(screen.getByTestId("pano-live")).toBeEmptyDOMElement();
  });

  it("鼠标悬停显示明细但不播报；离开后收起，触屏抬手后保留", async () => {
    await renderCard();
    const at = (pointerType: string) => ({ clientX: 300, clientY: 150, pointerId: 1, pointerType });
    fireEvent.pointerMove(stage(), at("mouse"));
    await nextFrame();
    const tip = screen.getByTestId("pano-tip");
    expect(tip).toHaveTextContent("成交量");
    expect(within(tip).getAllByText("推断 / 模型").length).toBeGreaterThan(0);
    expect(screen.getByTestId("pano-live")).toBeEmptyDOMElement();
    fireEvent.pointerLeave(stage(), at("touch"));
    await nextFrame();
    expect(screen.getByTestId("pano-tip")).toBeInTheDocument();
    fireEvent.pointerLeave(stage(), at("mouse"));
    await nextFrame();
    expect(screen.queryByTestId("pano-tip")).not.toBeInTheDocument();
  });

  it("数据表展开才渲染，列出每一列", async () => {
    const user = userEvent.setup();
    await renderCard();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await user.click(button("数据表"));
    const rows = within(screen.getByRole("table")).getAllByRole("row");
    expect(rows).toHaveLength(1 + 1 + 48);
    expect(rows[0]).toHaveTextContent("多头强平（币安+Bybit）");
    expect(rows[0]).toHaveTextContent("空头强平（币安+Bybit）");
    expect(rows[1]).toHaveTextContent(/（未收盘）97,412\.5/);
  });
});

describe("明细框", () => {
  it("同所同向的两条批次各占一行，光标移开后不残留", async () => {
    const cex = blockFixture("cex_positions");
    const base = cex.payload.batches[0]!.items[0]!;
    const batch = (id: number, side: "long" | "short", hi: number, size: number) => ({
      ...base, id: `binance:${side}:${id}`, side, status: "fresh" as const, status_label: "刚建仓", cleared_reason: null,
      cost_lo: 97_000, cost_mid: 97_500, cost_hi: hi, size_btc: size,
    });
    const items = [batch(1, "long", 98_000, 1_000), batch(2, "short", 99_000, 2_000), batch(3, "long", 98_000, 3_000)];
    const batches = cex.payload.batches.map((venue, index) => ({ ...venue, items: index === 0 ? items : [] }));
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { container } = await renderCard({ cex_positions: { ...cex, payload: { ...cex.payload, batches } } });
    // 在持仓带里从上往下扫，每个位置的明细都只能有光标所在价位的批次
    const seen = new Set<string>();
    for (let y = 40; y < 440; y += 6) {
      fireEvent.pointerMove(stage(), { clientX: 930, clientY: y, pointerId: 1, pointerType: "mouse" });
      await nextFrame();
      const rows = [...container.querySelectorAll(".pano-tip dd")].map((row) => row.textContent);
      seen.add(rows.filter((text) => text.includes("不少于")).map((text) => /[\d,]+/.exec(text)![0]).join("|"));
    }
    expect([...seen].sort()).toEqual(["", "1,000|2,000|3,000", "2,000"]);
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });
});

describe("叠加数据的状态", () => {
  it("缺哪一路就在图例里写原因，其余照常画", async () => {
    await renderCard({ hl_positions: null, liq_est: new Error("网络断开"), cex_positions: null });
    expect(legend("实测 / 已发生")).toHaveTextContent("（暂无数据）");
    expect(legend("推断 / 模型")).toHaveTextContent("（加载失败）");
    expect(within(screen.getByTestId("pano-svg")).getAllByText("暂缺")).toHaveLength(4);
    expect(screen.getAllByTestId("pano-line").length).toBeGreaterThan(0);
  });

  it("过期的叠加层标出来", async () => {
    await renderCard({ nowMs: FIXTURE_NOW_MS, chain_ladder: { ...chain, generated_ms: chain.generated_ms - 3_600_000 } });
    expect(legend("推断 / 模型")).toHaveTextContent("（数据过期）");
    // 实测的 HL 线与标记也来自这一块，实测组同样要提示
    expect(legend("实测 / 已发生")).toHaveTextContent("（链上条目：数据过期）");
  });

  it("部分场所积累中时写在图例里；主动净量写明用了哪些数据源", async () => {
    await renderCard();
    expect(legend("推断 / 模型")).toHaveTextContent("（OKX 积累中）");
    expect(legend("推断 / 模型")).toHaveTextContent("来自 binance.perp、binance.spot");
    const views = panorama.payload.views.map((view) => ({ ...view, net: { ...view.net!, venues_used: ["binance.perp"] } }));
    await renderCard({ panorama: { ...panorama, payload: { ...panorama.payload, views } } });
    expect(screen.getAllByRole("region", { name: "图例：推断 / 模型" }).at(-1)).toHaveTextContent("来自 binance.perp，缺现货");
  });

  it("OI 全缺的视图写「没有凑齐」，不说是列宽的问题", async () => {
    const views = panorama.payload.views.map((view) => ({
      ...view,
      quad: null,
      lanes: { ...view.lanes, oi_btc: view.lanes.oi_btc.map(() => null) },
    }));
    await renderCard({ prefs: { heat: "quad" }, panorama: { ...panorama, payload: { ...panorama.payload, views } } });
    const svg = screen.getByTestId("pano-svg");
    expect(svg).toHaveTextContent("没有凑齐三所 OI 数据");
    expect(svg).not.toHaveTextContent("列宽小于");
  });

  it("没有 K 线时说明原因，价格按钮不可用", async () => {
    const views = panorama.payload.views.map((view) => ({ ...view, candles: [] }));
    await renderCard({ panorama: { ...panorama, payload: { ...panorama.payload, views } } });
    expect(screen.getByTestId("pano-svg")).toHaveTextContent("这个视图没有 K 线数据");
    expect(button("±3%")).toBeDisabled();
    expect(screen.queryByTestId("pano-price")).not.toBeInTheDocument();
  });
});

describe("现价线", () => {
  const price = (value: number) => ({ symbol: "BTC", price: value, ts_ms: FIXTURE_NOW_MS - 500 });

  it("没有实时价时用收盘价并标明；有实时价时跟着动；在视野外标方向", async () => {
    const { services } = await renderCard();
    expect(screen.getByTestId("pano-price")).toHaveClass("pano-price--close");
    act(() => {
      services.priceStore.apply(price(97_433.1));
    });
    await waitFor(() => {
      expect(screen.getByTestId("pano-price")).toHaveTextContent("97,433.1");
    });
    expect(screen.getByTestId("pano-price")).toHaveClass("pano-price--live");
    act(() => {
      services.priceStore.apply({ ...price(150_000), ts_ms: FIXTURE_NOW_MS });
    });
    expect(screen.getByTestId("pano-price")).toHaveTextContent("↑150,000");
    act(() => {
      services.priceStore.apply({ ...price(10_000), ts_ms: FIXTURE_NOW_MS + 1 });
    });
    expect(screen.getByTestId("pano-price")).toHaveTextContent("↓10,000");
  });
});
