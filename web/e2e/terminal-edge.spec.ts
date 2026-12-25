import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { FIXTURES_DIR, fixturesWithExtraSentinel, replayMarket, stackFromEnv } from "./stack.ts";
import { card, logout, openTerminal as openTerminalWith } from "./terminalPage.ts";

/** 终端页的边角情形：窄屏下的梯度图明细、哪些没见过的哨兵事件不该当作新事件。数据同样来自夹具回放。 */
interface SentinelsFixture {
  readonly payload: { readonly events: readonly unknown[] };
}
const SENTINELS = JSON.parse(
  readFileSync(path.join(FIXTURES_DIR, "sentinels.envelope.json"), "utf8"),
) as SentinelsFixture;
/**
 * 窄屏用例的视口，以及明细里数值一栏的尺寸界限（像素）：修复前这一栏只有二十来像素宽，
 * 一句话被折成六行；修复后应有一百五十像素以上、至多折两三行。
 */
const NARROW_VIEWPORT = { width: 375, height: 812 } as const;
const MIN_DETAIL_VALUE_PX = 150;
const MAX_DETAIL_VALUE_HEIGHT_PX = 60;
const STALE_EVENT_TITLE = "端到端补算出的旧事件";
const AWAY_EVENT_TITLE = "端到端离开期间的事件";

const { code, env } = stackFromEnv();

function openTerminal(page: Page): Promise<void> {
  return openTerminalWith(page, code);
}

test.describe.configure({ mode: "serial" });

test("窄屏（375px）下点开已发生一侧的条目：明细占满整行，读得出价位与时间", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);
  const ladder = card(page, "价格梯度图");
  await ladder.getByRole("button", { name: "显示全部", exact: true }).click();
  const chip = ladder.locator(".lrow__cell--past button.lchip").first();
  await chip.scrollIntoViewIfNeeded();
  await chip.click();
  await expect(chip).toHaveAttribute("aria-expanded", "true");
  const detail = ladder.getByRole("tooltip");
  await expect(detail).toBeVisible();
  // 留一张整页截图（test-results/ 下，不进仓库），方便人工看窄屏排版。
  await page.screenshot({ path: testInfo.outputPath("terminal-375.png"), fullPage: true });

  const box = await detail.boundingBox();
  const row = await ladder.locator(".lrow--bucket", { has: page.getByRole("tooltip") }).boundingBox();
  if (box === null || row === null) throw new Error("量不到明细浮层或所在行的位置");
  // 浮层与整行同宽（不再挤在一百来像素的单元格里），也不伸出屏幕。
  expect(Math.abs(box.width - row.width)).toBeLessThanOrEqual(2);
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(NARROW_VIEWPORT.width);
  // 每一行的数值都有地方放：不被压成一两个字一行，也不溢出框外。
  const values = await detail.locator("dd").all();
  expect(values.length).toBeGreaterThan(0);
  for (const value of values) {
    const size = await value.boundingBox();
    if (size === null) throw new Error("量不到明细数值的位置");
    expect(size.width).toBeGreaterThanOrEqual(MIN_DETAIL_VALUE_PX);
    expect(size.height).toBeLessThanOrEqual(MAX_DETAIL_VALUE_HEIGHT_PX);
    expect(size.x + size.width).toBeLessThanOrEqual(box.x + box.width);
  }

  await logout(page);
});

test("窄屏（375px）：梯度图两侧的列标题都放得下，不折行", async ({ page }) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);
  const ladder = card(page, "价格梯度图");
  const heads = ladder.locator(".ladder__cols > span");
  await expect(heads).toHaveText(["已发生", /^价位/, "参考价位"]);
  await heads.first().scrollIntoViewIfNeeded();
  const [left, right] = [await heads.first().boundingBox(), await heads.last().boundingBox()];
  if (left === null || right === null) throw new Error("量不到梯度图列标题的位置");
  // 折成两行时高度会翻倍；左列「已发生」只有三个字，拿它当一行的高度。
  expect(Math.abs(left.height - right.height)).toBeLessThanOrEqual(1);
  expect(right.x + right.width).toBeLessThanOrEqual(NARROW_VIEWPORT.width);
  await logout(page);
});

test("推来一条发生已久的未见事件（重启补算带出来的）：列表里多一条，但不高亮", async ({ page }) => {
  await replayMarket(env, { keepTimes: true });
  await openTerminal(page);
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  const before = SENTINELS.payload.events.length;
  await expect(items).toHaveCount(before);

  const extra = await fixturesWithExtraSentinel(env, STALE_EVENT_TITLE, "stale");
  try {
    await replayMarket(env, { keepTimes: true, fixturesDir: extra.dir });
  } finally {
    await extra.remove();
  }

  await expect(items).toHaveCount(before + 1);
  await expect(items.first()).toContainText(STALE_EVENT_TITLE);
  await expect(sentinels.locator(".is-fresh")).toHaveCount(0);

  await logout(page);
});

test("离开终端页期间产生的事件：回来后在列表里，但不当作新事件高亮", async ({ page }) => {
  await replayMarket(env, { keepTimes: true });
  await openTerminal(page);
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  const before = SENTINELS.payload.events.length;
  await expect(items).toHaveCount(before);

  await page.getByRole("link", { name: "妖币雷达" }).click();
  await expect(page).toHaveURL(/\/squeeze$/);
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  // 人不在终端页时来了一条刚发生的事件。
  const extra = await fixturesWithExtraSentinel(env, AWAY_EVENT_TITLE);
  try {
    await replayMarket(env, { keepTimes: true, fixturesDir: extra.dir });
  } finally {
    await extra.remove();
  }

  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect(page).toHaveURL(/\/terminal$/);
  await expect(items).toHaveCount(before + 1);
  await expect(items.first()).toContainText(AWAY_EVENT_TITLE);
  // 回来时已经在列表里的事件只当基线：不高亮（提示音与通知也由同一个判断决定）。
  await expect(sentinels.locator(".is-fresh")).toHaveCount(0);

  await logout(page);
});
