import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PrefsProvider } from "../../app/PrefsProvider.tsx";
import { ServicesContext } from "../../app/servicesContext.ts";
import type { AppServices } from "../../app/servicesContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { parseEnvelope } from "../../contract/index.ts";
import { blockFixture, p6Fixture, rawLegacyFixture } from "../../test/fixtures.ts";
import type { FetchSnapshotFn } from "../../data/history.ts";
import type { PriceState } from "../../data/price.ts";
import { createReplaySource } from "../../data/replaySource.ts";
import { FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../../test/render.tsx";
import type { FakeServices } from "../../test/render.tsx";
import { PANORAMA_CONFIG } from "./config.ts";
import { PanoramaCard } from "./PanoramaCard.tsx";
import { installFakeCanvas } from "./testing/fakeCanvas.ts";
import type { FakeContext } from "./testing/fakeCanvas.ts";
import { nextFrame, renderCard, stage } from "./testing/renderCard.tsx";

/** 右边缘那一根、加仓均价线、箱体框、连滚换周期：从数据块到画面的整条路。 */

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const legend = (name: string) => screen.getByRole("region", { name: `图例：${name}` });
const firstRow = () => within(screen.getByRole("table")).getAllByRole("row")[1]!;
const front = (made: readonly FakeContext[]) => made[1]!.of("clearRect").length;

function tick(services: FakeServices, price: number, tsMs: number): void {
  act(() => {
    services.priceStore.apply({ symbol: "BTC", price, ts_ms: tsMs });
  });
}

/** 光标移到最右侧那一根上，读明细。 */
async function liveDetail(): Promise<HTMLElement> {
  fireEvent.keyDown(stage(), { key: "ArrowRight" });
  await nextFrame();
  return screen.getByTestId("pano-cursor");
}

describe("未收盘的 K 线", () => {
  it("明细跟着实时价走：收盘取最新，高点只增不减", async () => {
    const { services } = await renderCard();
    const detail = await liveDetail();
    expect(detail).toHaveTextContent("未收盘");
    tick(services, 97_600, FIXTURE_NOW_MS);
    expect(detail).toHaveTextContent("97,600");
    tick(services, 97_450, FIXTURE_NOW_MS + 1);
    expect(detail).toHaveTextContent("97,450");
    expect(detail).toHaveTextContent("97,600");
  });

  it("换了快照而刚走完的那一分钟还没入库：收到过的高点不丢", async () => {
    const { services } = await renderCard({ prefs: { viewId: "7d" } });
    const detail = await liveDetail();
    tick(services, 97_900, FIXTURE_NOW_MS);
    tick(services, 97_500, FIXTURE_NOW_MS + 30_000);
    const next = structuredClone(blockFixture("panorama"));
    const envelope = { ...next, generated_ms: FIXTURE_NOW_MS + 65_000, payload: { ...next.payload, as_of_ms: FIXTURE_NOW_MS + 65_000 } };
    services.replies.panorama = { status: "ok", envelope, etag: '"next"' };
    services.clock.nowMs = FIXTURE_NOW_MS + 66_000;
    await act(() => services.blockStore.refresh("panorama"));
    tick(services, 97_510, FIXTURE_NOW_MS + 66_000);
    expect(detail).toHaveTextContent("97,510");
    expect(detail).toHaveTextContent("97,900");
  });

  it("从实时切到回放：之前收到的实时价不带过去", async () => {
    const services = fakeServices();
    const tree = (value: AppServices) => (
      <ServicesContext value={value}>
        <PrefsProvider><MemoryRouter><PanoramaCard /></MemoryRouter></PrefsProvider>
      </ServicesContext>
    );
    await services.blockStore.refresh("panorama");
    const { rerender } = render(tree(services));
    tick(services, 97_900, FIXTURE_NOW_MS);
    expect(await liveDetail()).toHaveTextContent("97,900");

    const envelope = blockFixture("panorama");
    const snapshot = { generatedMs: FIXTURE_NOW_MS, lastSeenMs: FIXTURE_NOW_MS };
    const fetchSnapshotFn = (() => Promise.resolve({ status: "ok", envelope, snapshot })) as unknown as FetchSnapshotFn;
    const source = createReplaySource({ symbol: "BTC", nowMs: services.nowMs, fetchSnapshotFn });
    source.blockStore.moveTo(FIXTURE_NOW_MS);
    rerender(tree({ ...services, blockStore: source.blockStore, priceStore: source.priceStore, priceFeed: source.priceFeed }));
    await act(() => source.blockStore.refresh("panorama"));
    const detail = await liveDetail();
    expect(detail).toHaveTextContent("97,412.5");
    expect(detail).not.toHaveTextContent("97,900");
  });

  it("价格延迟就停更；恢复后接着走", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const made = installFakeCanvas();
    const { services } = await renderCard();
    tick(services, 97_600, FIXTURE_NOW_MS);
    const before = front(made);
    // 成交时刻早已过了延迟门槛：价格照收，但不推动这一根。
    services.clock.nowMs = FIXTURE_NOW_MS + APP_CONFIG.terminal.price.staleMs + 60_000;
    tick(services, 97_900, FIXTURE_NOW_MS + 1_000);
    act(() => { vi.advanceTimersByTime(APP_CONFIG.terminal.price.tickMs * 2); });
    expect(front(made)).toBe(before);
    tick(services, 97_700, services.clock.nowMs);
    expect(front(made)).toBe(before + 1);
  });

  it("回放：价格来自快照，不算实时，按快照原样画", async () => {
    const fake = fakeServices();
    const fixed: PriceState = { tick: { symbol: "BTC", price: 99_000, ts_ms: FIXTURE_NOW_MS }, receivedAtMs: null };
    await fake.blockStore.refresh("panorama");
    renderWithApp(<PanoramaCard />, { services: { ...fake, priceStore: { ...fake.priceStore, getState: () => fixed } } });
    await nextFrame();
    const detail = await liveDetail();
    expect(detail).toHaveTextContent("97,412.5");
    expect(detail).not.toHaveTextContent("99,000");
  });

  it("关掉 K 线图层后不再画它，图例也撤掉", async () => {
    const made = installFakeCanvas();
    const { services } = await renderCard({ prefs: { layers: { candles: false } } });
    expect(legend("实测 / 已发生")).not.toHaveTextContent("未收盘的 K 线");
    const before = front(made);
    tick(services, 97_600, FIXTURE_NOW_MS);
    expect(front(made)).toBe(before);
  });
});

describe("旧快照", () => {
  it.each(["1h", "4h", "12h", "24h", "72h", "7d"])("%s：没有新字段也照常打开，不画、不报错", async (viewId) => {
    const errors = vi.spyOn(console, "error");
    const made = installFakeCanvas();
    const panorama = parseEnvelope("panorama", rawLegacyFixture("panorama-1.0"));
    const { services } = await renderCard({ panorama, prefs: { viewId } });
    expect(stage()).toBeInTheDocument();
    expect(screen.queryAllByTestId("pano-entry")).toHaveLength(0);
    expect(screen.queryByText("未收盘的 K 线")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "数据表" }));
    expect(firstRow()).not.toHaveTextContent("未收盘");
    const before = front(made);
    tick(services, 97_600, FIXTURE_NOW_MS);
    expect(front(made)).toBe(before);
    expect(errors).not.toHaveBeenCalled();
  });
});

describe("加仓均价线", () => {
  it("两侧各一条，图例写明口径与读数；开关可关", async () => {
    const user = userEvent.setup();
    await renderCard();
    expect(screen.getAllByTestId("pano-entry").map((node) => node.textContent)).toEqual([
      "多头加仓均价 97,412.4 · 被套 $13.1M",
      "空头加仓均价 97,410.4 · 被套 $2.0M",
    ]);
    const measured = legend("实测 / 已发生");
    expect(measured).toHaveTextContent("实测，只含被追踪地址，按窗口内加仓算");
    expect(measured).toHaveTextContent("多头均价 97,412.4（7 户");
    await user.click(screen.getByRole("button", { name: "加仓均价" }));
    expect(screen.queryAllByTestId("pano-entry")).toHaveLength(0);
    expect(measured).not.toHaveTextContent("HL 加仓均价");
  });

  it("户数不足的一侧不画，图例写明", async () => {
    await renderCard({ prefs: { viewId: "4h" } });
    expect(screen.getAllByTestId("pano-entry")).toHaveLength(1);
    expect(legend("实测 / 已发生")).toHaveTextContent("空头不足 5 户，不给均价");
  });

  it("图例写明统计从何时起；整项都没有时写明原因，不画线", async () => {
    const first = await renderCard({ prefs: { viewId: "7d" } });
    expect(legend("实测 / 已发生")).toHaveTextContent(/统计从 .+ 起，再往前没有被追踪的成交/);
    first.unmount();
    await renderCard({ prefs: { viewId: "1h" } });
    expect(screen.queryAllByTestId("pano-entry")).toHaveLength(0);
    expect(legend("实测 / 已发生")).toHaveTextContent("这个视图没有：时间窗内加过仓的被追踪地址，两侧户数都不足");
  });
});

describe("箱体框", () => {
  it("默认关；选「双」画出两个周期，已破位的是虚线样式；选择存在本机", async () => {
    const user = userEvent.setup();
    await renderCard({ range: p6Fixture("range") });
    const group = screen.getByRole("group", { name: "箱体框" });
    expect(within(group).getByRole("radio", { name: "关" })).toBeChecked();
    expect(screen.queryAllByTestId("pano-box")).toHaveLength(0);
    await user.click(within(group).getByRole("radio", { name: "双" }));
    const classes = screen.getAllByTestId("pano-box").map((node) => node.getAttribute("class"));
    expect(classes).toContain("pano-box pano-box--4h");
    expect(classes).toContain("pano-box pano-box--1h");
    expect(classes).toContain("pano-box pano-box--1h pano-box--broken");
    expect(JSON.parse(window.localStorage.getItem(PANORAMA_CONFIG.storageKey)!)).toMatchObject({ rangeBox: "both" });
    await user.click(within(group).getByRole("radio", { name: "关" }));
    expect(screen.queryAllByTestId("pano-box")).toHaveLength(0);
  });

  it("没有箱体数据时不画，图例写明原因", async () => {
    await renderCard({ range: null, prefs: { rangeBox: "both" } });
    expect(screen.queryAllByTestId("pano-box")).toHaveLength(0);
    expect(legend("实测 / 已发生")).toHaveTextContent(/动态箱体.*暂无/);
  });
});

describe("手机上滑过图去看下面的卡片", () => {
  const at = (clientY: number) => ({ clientX: 300, clientY, pointerId: 1, pointerType: "touch" });
  const auto = () => screen.getByRole("button", { name: "价格自适应" });

  it("浏览器收走手势后价格轴仍是自适应；真的上下拖才转手动", async () => {
    await renderCard();
    fireEvent.pointerDown(stage(), at(200));
    fireEvent.pointerMove(stage(), at(170));
    fireEvent.pointerCancel(stage(), at(170));
    await nextFrame();
    expect(auto()).toHaveAttribute("aria-pressed", "true");
    fireEvent.pointerDown(stage(), at(200));
    fireEvent.pointerMove(stage(), at(170));
    fireEvent.pointerUp(stage(), at(170));
    await nextFrame();
    expect(auto()).toHaveAttribute("aria-pressed", "false");
  });
});

describe("缩到头再连滚", () => {
  const roll = (times: number) => {
    for (let index = 0; index < times; index += 1) fireEvent.wheel(stage(), { clientX: 300, clientY: 150, deltaY: 100 });
  };

  it("第三次换到相邻的更长周期，并记在本机", async () => {
    await renderCard();
    roll(2);
    expect(stage()).toHaveAccessibleName("主战区全景图，近 24 小时");
    roll(1);
    expect(stage()).toHaveAccessibleName("主战区全景图，近 72 小时");
    expect(JSON.parse(window.localStorage.getItem(PANORAMA_CONFIG.storageKey)!)).toMatchObject({ viewId: "72h" });
  });

  it("页面正在滚动时经过图上不换", async () => {
    await renderCard();
    fireEvent.scroll(document);
    roll(6);
    expect(stage()).toHaveAccessibleName("主战区全景图，近 24 小时");
  });

  it("价格预设五档都在，按快照最近的价格取上下范围", async () => {
    const user = userEvent.setup();
    await renderCard();
    const names = within(screen.getByRole("group", { name: "缩放与价格范围" }))
      .getAllByRole("button")
      .map((node) => node.textContent)
      .filter((text) => text.startsWith("±"));
    expect(names).toEqual(["±3%", "±5%", "±10%", "±20%", "±35%"]);
    await user.click(screen.getByRole("button", { name: "±35%" }));
    await nextFrame();
    expect(screen.getByRole("button", { name: "价格自适应" })).toHaveAttribute("aria-pressed", "false");
    expect(blockFixture("panorama").payload.views[3]!.live_candle![4]).toBe(97_412.5);
  });
});
