import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { chainBaseUrl, replayChain, startChainStack } from "./chainStack.ts";
import { FIXTURES_DIR, replayMarket } from "./stack.ts";
import type { Stack } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 链上区块、全景图与两处双块合并的用例。数据来自 `python -m market replay` 与 `python -m chain replay`
 * （契约样例），不连任何数据源；自带一套中继，不影响其它用例共用的那一套。
 */
interface LadderFixture {
  readonly cadence_s: number;
  readonly payload: {
    readonly rule_version: string;
    readonly upcoming: readonly unknown[];
    readonly past: readonly unknown[];
  };
}
interface SentinelsFixture {
  readonly payload: { readonly events: readonly unknown[] };
}
function fixture(block: string): unknown {
  return JSON.parse(readFileSync(path.join(FIXTURES_DIR, `${block}.envelope.json`), "utf8"));
}
function ladderSize(block: "ladder" | "chain_ladder"): number {
  const { payload } = fixture(block) as LadderFixture;
  return payload.upcoming.length + payload.past.length;
}
function ruleVersion(block: "ladder" | "chain_ladder"): string {
  return (fixture(block) as LadderFixture).payload.rule_version;
}
function eventCount(block: "sentinels" | "chain_sentinels"): number {
  return (fixture(block) as SentinelsFixture).payload.events.length;
}
const CHAIN_BLOCKS = [
  "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels", "chain_sentinel_stats",
];
/** 前端每 15s 重算一次块年龄，标记的出现最多滞后这么久，再留余量。 */
const ALERT_TIMEOUT_MS = 30_000;
const STALE_AGE_S = (fixture("chain_ladder") as LadderFixture).cadence_s * 4;
/** 推完块之后等这么久再断言「没有发出请求」。 */
const NO_REQUEST_SETTLE_MS = 3_000;
const NARROW_VIEWPORT = { width: 375, height: 812 } as const;
/** 完整的 40 位钱包地址；页面上只允许出现截断形式。 */
const FULL_ADDRESS = /0x[0-9a-fA-F]{40}/;

let stack: Stack;

test.use({ baseURL: chainBaseUrl() });
test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  stack = await startChainStack();
});

test.afterAll(async () => {
  await stack.stop();
});

function open(page: Page): Promise<void> {
  return openTerminal(page, stack.code);
}

function watchCsp(page: Page): string[] {
  const violations: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) violations.push(message.text());
  });
  return violations;
}

test("先只有行情侧，链上块推来后不刷新页面就合并进来", async ({ page }, testInfo) => {
  const violations = watchCsp(page);
  await replayMarket(stack.env, { prices: 1 });
  await open(page);
  const ladder = card(page, "价格梯度图");
  const sentinels = card(page, "哨兵");
  const meta = ladder.getByTestId("ladder-meta");
  await ladder.getByRole("button", { name: "显示全部", exact: true }).click();

  // 链上服务还没推过：两张双块卡片照常显示行情侧，并说明缺了哪一侧；链上自己的卡写「暂无数据」。
  await expect(meta).toContainText(` ${ladderSize("ladder")} 条`);
  await expect(ladder.getByRole("note")).toContainText("链上侧暂无数据");
  await expect(sentinels.getByTestId("sentinel-item")).toHaveCount(eventCount("sentinels"));
  await expect(sentinels.getByRole("note")).toContainText("链上侧暂无数据");
  await expect(card(page, "主战区全景图")).toContainText("暂无数据");
  const magnet = page.getByRole("group", { name: "HL 清算磁力" });
  await expect(magnet).toContainText("暂无数据");

  let pageLoads = 0;
  page.on("load", () => {
    pageLoads += 1;
  });
  await replayChain(stack.env);

  await expect(meta).toContainText(` ${ladderSize("ladder") + ladderSize("chain_ladder")} 条`);
  await expect(ladder.getByRole("note")).toHaveCount(0);
  await expect(ladder.locator("button.lchip--est").first()).toBeVisible();
  await expect(sentinels.getByTestId("sentinel-item")).toHaveCount(
    eventCount("sentinels") + eventCount("chain_sentinels"),
  );
  // 链上侧第一次到：它带来的事件都是历史，不高亮。
  await expect(sentinels.locator(".is-fresh")).toHaveCount(0);
  await expect(magnet).toContainText("覆盖率");
  await expect(card(page, "主战区全景图").locator("canvas").first()).toBeVisible();
  await expect(page.getByRole("group", { name: "Hyperliquid 持仓层" })).toContainText("覆盖率");
  expect(pageLoads).toBe(0);

  // 地址只以截断形式出现（可见文字与全部属性都算）。
  expect(await page.content()).not.toMatch(FULL_ADDRESS);
  await page.screenshot({ path: testInfo.outputPath("terminal-chain.png"), fullPage: true });
  expect(violations).toEqual([]);
  await logout(page);
});

test("链上事件也有历史统计徽标，点开是链上那一份；梯度图写明两侧的规则版本", async ({ page }, testInfo) => {
  await replayMarket(stack.env, { prices: 1 });
  await replayChain(stack.env);
  await open(page);
  const badge = card(page, "哨兵").getByRole("button", { name: /近 30 日 n=41/ }).first();
  await badge.click();
  const drawer = page.getByRole("dialog", { name: "哨兵体检" });
  await expect(drawer).toContainText("hl_smart_move");
  await expect(drawer).toContainText("chain-sentinel-rules-v3");
  await expect(drawer.getByRole("region", { name: "线上" })).toContainText("n=41");
  await expect(drawer.getByRole("table", { name: "同期基准" })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("chain-sentinel-stats.png") });
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);

  const versions = `${ruleVersion("ladder")}、${ruleVersion("chain_ladder")}`;
  await expect(card(page, "价格梯度图")).toContainText(`自定基线（${versions}）`);
  await logout(page);
});

test("新类别可以单独开关；估算类用虚线样式", async ({ page }) => {
  await replayMarket(stack.env, { prices: 1 });
  await replayChain(stack.env);
  await open(page);
  const ladder = card(page, "价格梯度图");
  await ladder.getByRole("button", { name: "显示全部", exact: true }).click();
  const estimates = ladder.locator("button.lchip--est", { hasText: "清算（模型）" });
  await expect(estimates.first()).toHaveCSS("border-top-style", "dashed");
  await expect(ladder.locator("button.lchip:not(.lchip--est)").first()).toHaveCSS("border-top-style", "solid");

  const toggle = ladder.getByRole("group", { name: "类别开关" }).getByRole("button", { name: /清算估算带（模型）/ });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(estimates).toHaveCount(0);
  await toggle.click();
  await expect(estimates.first()).toBeVisible();
  await logout(page);
});

test("窄屏（375px）：整页没有横向溢出", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await replayMarket(stack.env, { prices: 1 });
  await replayChain(stack.env);
  await open(page);
  await expect(card(page, "主战区全景图").locator("canvas").first()).toBeVisible();
  await expect(card(page, "价格梯度图").locator("button.lchip--est").first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("terminal-chain-375.png"), fullPage: true });
  const overflow = await page.evaluate<number>("document.documentElement.scrollWidth - window.innerWidth");
  expect(overflow).toBeLessThanOrEqual(0);
  await logout(page);
});

test("停在妖币页时不请求链上块，进了终端页才开始请求", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => {
    const match = /^\/api\/blocks\/([^/?]+)/.exec(new URL(request.url()).pathname);
    if (match?.[1] !== undefined && CHAIN_BLOCKS.includes(match[1])) requested.push(match[1]);
  });
  await page.goto("/login");
  await page.getByLabel("订阅码").fill(stack.code);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  await replayChain(stack.env);
  await page.waitForTimeout(NO_REQUEST_SETTLE_MS);
  expect(requested).toEqual([]);

  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect.poll(() => new Set(requested).size).toBe(CHAIN_BLOCKS.length);
  await logout(page);
});

test("只有链上侧停更：标在链上侧，行情侧照常；顶部告警条列出过期的块", async ({ page }, testInfo) => {
  // 链上块的生成时刻先倒退到过期线之外，再打开页面；行情侧是刚推的。
  await stack.stop();
  stack = await startChainStack();
  await replayChain(stack.env, { ageS: STALE_AGE_S });
  await replayMarket(stack.env, { prices: 1 });
  await open(page);
  const ladder = card(page, "价格梯度图");
  await expect(ladder.getByRole("note")).toContainText("链上侧数据过期", { timeout: ALERT_TIMEOUT_MS });
  await expect(ladder).not.toHaveClass(/panel--stale/);
  await expect(ladder.locator("button.lchip--stale").first()).toBeVisible();
  await expect(card(page, "哨兵").getByRole("note")).toContainText("链上侧数据过期");
  await expect(card(page, "主战区全景图")).toHaveClass(/panel--stale/);
  await expect(page.getByRole("alert").filter({ hasText: "链上梯度" }).first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("terminal-chain-stale.png"), fullPage: true });
  await logout(page);
});
