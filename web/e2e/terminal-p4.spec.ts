import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { expectInside, expectNoSideScroll, scoreCard } from "./p4Page.ts";
import { p4BaseUrl, publishP4, startP4Stack } from "./p4Stack.ts";
import { FIXTURES_DIR } from "./stack.ts";
import type { Stack } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/** 终端页上 P4 的内容：评分卡、哨兵徽标与体检、疑似拐点、宏观已接入态。数据是契约样例，不连任何数据源。 */
interface ScoreFixture {
  readonly payload: {
    readonly factors: readonly unknown[];
    readonly disclosure: { readonly notes: readonly string[] };
  };
}
const SCORE = JSON.parse(readFileSync(path.join(FIXTURES_DIR, "score.envelope.json"), "utf8")) as ScoreFixture;
const NARROW_VIEWPORT = { width: 375, height: 812 } as const;

let stack: Stack;

test.use({ baseURL: p4BaseUrl() });
test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  stack = await startP4Stack();
});
test.afterAll(async () => {
  await stack.stop();
});

function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) problems.push(message.text());
  });
  return problems;
}

async function rightEdge(target: Locator): Promise<number> {
  const box = await target.boundingBox();
  if (box === null) throw new Error("元素不可见，量不出位置");
  return box.x + box.width;
}

test("计算节点还没发 P4 的块：评分卡说明暂无数据，哨兵流没有徽标，其余卡片照常", async ({ page }) => {
  await openTerminal(page, stack.code);
  await expect(scoreCard(page)).toContainText("暂无数据：计算节点还没有推送过评分");
  // 这套中继里也没有链上的块，提示会把它们一并列在后面。
  await expect(page.getByText(/综合评分、哨兵体检.*还没有数据：计算节点尚未推送/)).toBeVisible();
  const sentinels = card(page, "哨兵");
  await expect(sentinels.getByTestId("sentinel-item").first()).toBeVisible();
  await expect(sentinels.getByRole("button", { name: /近 30 日 n=/ })).toHaveCount(0);
  await expect(card(page, "三级拐点").getByTestId("pivot-suspected")).toBeVisible();
  await expect(card(page, "资金费率").getByRole("row")).toHaveCount(5);
  await logout(page);
});

test("P4 的块一推来页面就显示：评分卡与口径、四个疑似拐点模型、宏观已接入条目", async ({ page }, testInfo) => {
  const problems = watchConsole(page);
  await openTerminal(page, stack.code);
  await expect(scoreCard(page)).toContainText("暂无数据");
  await publishP4(stack.env);

  // 事件流通知后自动拉取，不用刷新页面。
  await expect(scoreCard(page)).toContainText("+38");
  await expect(scoreCard(page)).toContainText("实验评分 · 先验等权 · 长历史检验不显著");
  await scoreCard(page).getByRole("button", { name: "口径与局限" }).click();
  const drawer = page.getByRole("dialog", { name: "综合评分：口径与局限" });
  for (const note of SCORE.payload.disclosure.notes) await expect(drawer).toContainText(note);
  // 计分的与只观察的各一张因子表，都有一行表头；再加一张线上与影子的对照。
  await expect(drawer.getByRole("table")).toHaveCount(3);
  await expect(drawer.getByRole("table", { name: /计分/ }).getByRole("row")).toHaveCount(SCORE.payload.factors.length + 2);
  await expect(drawer.getByRole("table", { name: "线上与影子对照" })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("score-drawer.png") });
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);

  const suspect = card(page, "三级拐点").getByRole("region", { name: "疑似拐点" });
  await expect(suspect.getByTestId("suspect-model")).toHaveCount(4);
  await expect(suspect).toContainText("1 / 4 个模型触发");
  await expect(card(page, "宏观")).toContainText("下一重要宏观事件");
  await expect(card(page, "宏观")).toContainText("链上净实现盈亏");
  // 提示里只剩链上的块（这套中继没有推，其中有一块叫「链上哨兵体检」），P4 的两块不再列为缺失。
  await expect(page.getByText(/(综合评分|(?<!链上)哨兵体检).*还没有数据：计算节点尚未推送/)).toHaveCount(0);

  // 日历的时刻后面带着「北京时间」：条目很窄时要折行，不能被相邻的条目盖住。
  const calendar = card(page, "宏观").locator(".macro__item", { hasText: "下一重要宏观事件" });
  const edge = await rightEdge(calendar);
  const times = await calendar.locator(".macrocal__when").all();
  expect(times).toHaveLength(3);
  for (const time of times) expect(await rightEdge(time)).toBeLessThanOrEqual(edge);
  await page.screenshot({ path: testInfo.outputPath("terminal-wide.png"), fullPage: true });
  expect(problems).toEqual([]);
  await logout(page);
});

test("哨兵徽标点开是体检抽屉：线上与回放分栏，样本不足时没有胜率", async ({ page }, testInfo) => {
  await publishP4(stack.env);
  await openTerminal(page, stack.code);
  const badge = card(page, "哨兵").getByRole("button", { name: /近 30 日 n=12 · 样本不足/ }).first();
  await badge.click();
  const drawer = page.getByRole("dialog", { name: "哨兵体检" });
  const live = drawer.getByRole("region", { name: "线上" });
  await expect(live).toContainText("n=12");
  await expect(live.getByRole("table")).toContainText("样本不足");
  await expect(live).not.toContainText("%");
  await expect(drawer.getByRole("region", { name: "回放" })).toContainText("样本内");
  await page.screenshot({ path: testInfo.outputPath("sentinel-stats.png") });
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);
  await expect(badge).toBeFocused();
  await logout(page);
});

test("窄屏（375px）：评分卡、疑似拐点与两个抽屉都不撑出横向滚动", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await publishP4(stack.env);
  await openTerminal(page, stack.code);
  await expect(scoreCard(page)).toContainText("+38");
  await page.getByRole("button", { name: "切换到浅色主题" }).click();
  await expectNoSideScroll(page);
  await page.screenshot({ path: testInfo.outputPath("terminal-375.png"), fullPage: true });

  await scoreCard(page).getByRole("button", { name: "口径与局限" }).click();
  await expect(page.getByRole("dialog", { name: "综合评分：口径与局限" })).toBeVisible();
  await expectNoSideScroll(page);
  await page.screenshot({ path: testInfo.outputPath("score-drawer-375.png") });
  for (const width of [360, 390]) {
    await page.setViewportSize({ width, height: NARROW_VIEWPORT.height });
    await expectNoSideScroll(page);
    await expectInside(page.getByRole("dialog", { name: "综合评分：口径与局限" }).locator(".scorecard"), width);
  }
  await page.keyboard.press("Escape");

  // 体检抽屉切到「全部」时有四张表：线上、回放、两份基准，也不能撑宽。
  await card(page, "哨兵").getByRole("button", { name: /近 30 日 n=12 · 样本不足/ }).first().click();
  const stats = page.getByRole("dialog", { name: "哨兵体检" });
  await stats.getByText("全部", { exact: true }).click();
  await expect(stats.getByRole("table", { name: "回放同期基准" })).toBeVisible();
  for (const width of [360, 390]) {
    await page.setViewportSize({ width, height: NARROW_VIEWPORT.height });
    await expectNoSideScroll(page);
    await expectInside(stats.locator(".shealth"), width);
  }
  await page.keyboard.press("Escape");
  await logout(page);
});
