import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { chainBaseUrl, replayChain, startChainStack } from "./chainStack.ts";
import { FIXTURES_DIR, fixturesWithExtraSentinel, replayMarket } from "./stack.ts";
import type { Stack } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 链上卡组的内容、全景图的视图与图层切换、链上侧新事件。数据来自两个 `replay` 命令（契约样例），
 * 期望值都从同一份样例读出，不写死条数；自带一套中继（与 chain.spec.ts 同端口，按文件顺序先后使用）。
 */
interface ViewFixture {
  readonly id: string;
  readonly cols: number;
  readonly quad: unknown;
  readonly live_candle: unknown;
}
interface HlFixture {
  readonly payload: {
    readonly coverage: { readonly pct: number };
    readonly smart_events: readonly unknown[];
  };
}
interface CexFixture {
  readonly payload: { readonly batches: readonly { readonly items: readonly unknown[] }[] };
}
interface LiqEstFixture {
  readonly payload: {
    readonly calibration: { readonly status: string };
    readonly profiles: readonly { readonly bands: readonly unknown[] }[];
    readonly swept: readonly unknown[];
  };
}
interface EventsFixture {
  readonly payload: { readonly events: readonly unknown[] };
}
function fixture(block: string): unknown {
  return JSON.parse(readFileSync(path.join(FIXTURES_DIR, `${block}.envelope.json`), "utf8"));
}
function sum(values: readonly number[]): number {
  return values.reduce((total, value) => total + value, 0);
}

const VIEWS = (fixture("panorama") as { readonly payload: { readonly views: readonly ViewFixture[] } }).payload.views;
const VIEW_NAME: Readonly<Record<string, string>> = {
  "1h": "近 1 小时", "4h": "近 4 小时", "12h": "近 12 小时", "24h": "近 24 小时", "72h": "近 72 小时", "7d": "近 7 天",
};
const HL = fixture("hl_positions") as HlFixture;
const CEX = fixture("cex_positions") as CexFixture;
const LIQ_EST = fixture("liq_est") as LiqEstFixture;
const MARKET_EVENTS = (fixture("sentinels") as EventsFixture).payload.events.length;
const CHAIN_EVENTS = (fixture("chain_sentinels") as EventsFixture).payload.events.length;
const EVENT_TOTAL = MARKET_EVENTS + CHAIN_EVENTS;
/** 每个块最多带 40 条事件：链上样例已经满了，再来一条就把最旧的一条挤出去。 */
const EVENT_TOTAL_WITH_EXTRA = MARKET_EVENTS + Math.min(CHAIN_EVENTS + 1, 40);
const EXTRA_CHAIN_TITLE = "端到端：链上侧新事件";
const [BACK, FRONT] = [0, 1] as const;

let stack: Stack;

test.use({ baseURL: chainBaseUrl() });
test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  stack = await startChainStack();
  await replayChain(stack.env);
});

test.afterAll(async () => {
  await stack.stop();
});

/** 灌一轮新的两侧数据，再打开终端页，返回全景图卡片。 */
async function openPanorama(page: Page): Promise<Locator> {
  await replayMarket(stack.env, { prices: 1 });
  await replayChain(stack.env);
  await openTerminal(page, stack.code);
  const pano = card(page, "主战区全景图");
  await expect(pano.getByRole("application")).toBeVisible();
  return pano;
}

/** 某张画布上不透明的像素数：0 就是什么都没画。 */
function paintedPixels(page: Page, index: number): Promise<number> {
  return page.evaluate<number>(`(() => {
    const canvas = document.querySelectorAll("canvas.pano-canvas")[${index}];
    const { data } = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
    let painted = 0;
    for (let i = 3; i < data.length; i += 4) if (data[i] !== 0) painted += 1;
    return painted;
  })()`);
}

/** 点分段选择器里的一项：单选框本体是视觉隐藏的，点的是它的标签面。 */
async function choose(pano: Locator, legend: string, label: string): Promise<void> {
  const group = pano.getByRole("group", { name: legend, exact: true });
  await group.locator(".seg__face", { hasText: new RegExp(`^${label}$`) }).click();
  await expect(group.getByRole("radio", { name: label, exact: true })).toBeChecked();
}

test("链上卡组：实测与估算分两组，九张卡都按样例出内容", async ({ page }) => {
  await openPanorama(page);
  const section = page.getByRole("region", { name: "链上持仓", exact: true });
  const measured = section.getByRole("group", { name: "Hyperliquid 持仓层", exact: true });
  const estimated = section.getByRole("group", { name: "交易所估算层", exact: true });
  for (const name of [
    "HL 持仓覆盖率 · 实测", "HL 清算地图 · 实测", "HL 成本带 · 实测",
    "HL 大户强平 · 实测", "HL 盈亏四象限 · 实测", "HL 聪明钱动向 · 实测",
  ]) {
    await expect(measured.getByRole("region", { name, exact: true })).toBeVisible();
  }
  for (const name of ["CEX 估算批次", "大户倾向 · 比例", "清算估算带 · 模型"]) {
    await expect(estimated.getByRole("region", { name, exact: true })).toBeVisible();
  }

  // 覆盖率、动向、批次、估算带的条数与样例一致。
  await expect(card(page, "HL 持仓覆盖率 · 实测")).toContainText(`${HL.payload.coverage.pct.toFixed(1)}%`);
  const more = card(page, "HL 聪明钱动向 · 实测").getByRole("button", { name: /条动向/ });
  if ((await more.count()) > 0) await more.click();
  await expect(measured.getByTestId("smart-event")).toHaveCount(HL.payload.smart_events.length);
  await expect(estimated.getByTestId("cex-batch")).toHaveCount(sum(CEX.payload.batches.map((row) => row.items.length)));
  await expect(estimated.getByTestId("liq-band")).toHaveCount(
    sum(LIQ_EST.payload.profiles.map((row) => row.bands.length)),
  );
  await expect(estimated.getByTestId("swept-band")).toHaveCount(LIQ_EST.payload.swept.length);
  await expect(estimated.getByTestId("tilt-row").first()).toBeVisible();

  // 没有校准过的模型：横幅说明，且估算带里不出现金额。
  const calibrated = LIQ_EST.payload.calibration.status === "calibrated";
  const banner = estimated.getByTestId("liq-est-banner");
  if (!calibrated) {
    await expect(banner).toContainText("未校准");
    for (const text of await estimated.getByTestId("liq-band").allTextContents()) {
      expect(text).not.toMatch(/\$[\d.,]+\s*[KMB]/);
    }
  }
  await logout(page);
});

test("全景图：六个视图都能切换，图名、摘要与数据表跟着换", async ({ page }) => {
  const pano = await openPanorama(page);
  const chart = pano.getByRole("application");
  await pano.getByRole("button", { name: "数据表", exact: true }).click();
  const rows = pano.locator(".pano-table tbody tr");
  for (const view of VIEWS) {
    await choose(pano, "时间范围", view.id);
    const name = VIEW_NAME[view.id] ?? view.id;
    await expect(chart).toHaveAccessibleName(`主战区全景图，${name}`);
    await expect(pano.getByTestId("pano-summary")).toContainText(`${name}全景`);
    await expect(rows).toHaveCount(view.cols + (view.live_candle === null ? 0 : 1));
    expect(await paintedPixels(page, FRONT)).toBeGreaterThan(0);
  }
  await logout(page);
});

test("全景图：四种热图各画各的；没有数据的视图说明原因，不留空白", async ({ page }) => {
  const pano = await openPanorama(page);
  const svg = pano.getByTestId("pano-svg");
  await choose(pano, "时间范围", "24h");
  for (const [label, legend] of [["主动净量", "净买"], ["四象限", "开仓"], ["HL 大户", "加仓"], ["大额成交", "上半圆"]] as const) {
    await choose(pano, "足迹热图", label);
    await expect(pano.locator(".pano-legend")).toContainText(legend);
    expect(await paintedPixels(page, BACK)).toBeGreaterThan(0);
  }
  await choose(pano, "足迹热图", "关");
  await expect.poll(() => paintedPixels(page, BACK)).toBe(0);
  await expect(pano.getByTestId("pano-summary")).toContainText("足迹热图已关闭");

  const noQuad = VIEWS.find((view) => view.quad === null);
  expect(noQuad).toBeDefined();
  await choose(pano, "时间范围", noQuad?.id ?? "");
  await choose(pano, "足迹热图", "四象限");
  await expect(svg).toContainText("这个视图没有四象限足迹");
  await logout(page);
});

test("全景图：图层逐个开关只影响自己；选择存在本机，刷新后保持", async ({ page }) => {
  const pano = await openPanorama(page);
  const svg = pano.getByTestId("pano-svg");
  const layers = pano.getByRole("group", { name: "图层开关", exact: true });
  const toggle = async (name: string, on: boolean): Promise<void> => {
    const button = layers.getByRole("button", { name, exact: true });
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", String(on));
  };
  // SVG 上的三层：关掉就没有，再开又回来，互不影响。
  for (const [name, testId] of [["结构线", "pano-line"], ["已发生", "pano-marker"], ["现价线", "pano-price"]] as const) {
    const marks = svg.getByTestId(testId);
    const before = await marks.count();
    expect(before).toBeGreaterThan(0);
    await toggle(name, false);
    await expect(marks).toHaveCount(0);
    await toggle(name, true);
    await expect(marks).toHaveCount(before);
  }
  // 两条右侧泳道连标题一起收起。按标题元素找：结构线里也有叫「HL 成本带」的条目。
  for (const [name, title] of [["清算带", "HL 清算"], ["持仓带", "HL 成本带"]] as const) {
    const heading = svg.locator("text.pano-ttl", { hasText: new RegExp(`^${title}$`) });
    await expect(heading).toHaveCount(1);
    await toggle(name, false);
    await expect(heading).toHaveCount(0);
    await toggle(name, true);
    await expect(heading).toHaveCount(1);
  }
  // 画布上的 K 线：关掉后上层画布的像素变少。
  const withCandles = await paintedPixels(page, FRONT);
  await toggle("K 线", false);
  await expect.poll(() => paintedPixels(page, FRONT)).toBeLessThan(withCandles);

  await choose(pano, "时间范围", "72h");
  await toggle("时间泳道", false);
  await page.reload();
  await expect(pano.getByRole("application")).toHaveAccessibleName(`主战区全景图，${VIEW_NAME["72h"]}`);
  await expect(layers.getByRole("button", { name: "K 线", exact: true })).toHaveAttribute("aria-pressed", "false");
  await expect(layers.getByRole("button", { name: "时间泳道", exact: true })).toHaveAttribute("aria-pressed", "false");
  await expect(layers.getByRole("button", { name: "结构线", exact: true })).toHaveAttribute("aria-pressed", "true");
  await logout(page);
});

test("全景图：按钮缩放与价格范围可用，复位回到默认视野", async ({ page }) => {
  const pano = await openPanorama(page);
  const zoom = pano.getByRole("group", { name: "缩放与价格范围", exact: true });
  const reset = zoom.getByRole("button", { name: "复位", exact: true });
  const auto = zoom.getByRole("button", { name: "价格自适应", exact: true });
  await expect(reset).toBeDisabled();
  await zoom.getByRole("button", { name: "放大时间轴", exact: true }).click();
  await expect(reset).toBeEnabled();
  await zoom.getByRole("button", { name: "±3%", exact: true }).click();
  await expect(auto).toHaveAttribute("aria-pressed", "false");
  await reset.click();
  await expect(reset).toBeDisabled();
  await expect(auto).toHaveAttribute("aria-pressed", "true");
  await logout(page);
});

test("链上侧来了新事件：不刷新页面就插到合并流最前并高亮，行情侧条目不受影响", async ({ page }) => {
  // 两侧都用样例原样的时刻：事件 id 由时刻算出，时刻不动才分得清哪一条是新来的。
  await replayMarket(stack.env, { keepTimes: true });
  await replayChain(stack.env, { keepTimes: true });
  await openTerminal(page, stack.code);
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  await expect(items).toHaveCount(EVENT_TOTAL);
  await expect(sentinels.locator(".is-fresh")).toHaveCount(0);
  let pageLoads = 0;
  page.on("load", () => {
    pageLoads += 1;
  });

  const extra = await fixturesWithExtraSentinel(stack.env, EXTRA_CHAIN_TITLE, "now", "chain_sentinels");
  try {
    await replayChain(stack.env, { keepTimes: true, fixturesDir: extra.dir });
  } finally {
    await extra.remove();
  }

  await expect(items.first()).toContainText(EXTRA_CHAIN_TITLE);
  await expect(items).toHaveCount(EVENT_TOTAL_WITH_EXTRA);
  const fresh = sentinels.locator('[data-testid="sentinel-item"].is-fresh');
  await expect(fresh).toHaveCount(1);
  await expect(fresh).toContainText(EXTRA_CHAIN_TITLE);
  expect(pageLoads).toBe(0);
  await logout(page);
});

test("全景图：窄屏（375px）下强平泳道的标题写明只含两所，整句都在图里", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const pano = await openPanorama(page);
  await choose(pano, "时间范围", "24h");
  const svg = pano.getByTestId("pano-svg");
  // 这一视图的强平额带下限标记，是标题最长的样子。
  const title = svg.locator("text.pano-ttl", { hasText: /^强平额 · 币安\+Bybit（↑ 空头 ↓ 多头，≥ 下限）$/ });
  await expect(title).toHaveCount(1);
  await title.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("panorama-375.png") });
  const [text, stage] = [await title.boundingBox(), await svg.boundingBox()];
  if (text === null || stage === null) throw new Error("量不到泳道标题的位置");
  expect(text.x).toBeGreaterThanOrEqual(stage.x);
  expect(text.x + text.width).toBeLessThanOrEqual(stage.x + stage.width);
  await logout(page);
});
