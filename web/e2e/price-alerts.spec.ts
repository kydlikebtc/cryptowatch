import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { RECORD_SCRIPT, TONES_PER_BEEP, titles, tones } from "./alertRecorder.ts";
import { pushPrice, stackFromEnv } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 到价提醒：从现价与梯度图条目设价位，价格越过时在任何页面提醒一次；几个标签页一致且只响一声；
 * 断线与关掉页面期间越过的，恢复后补上并注明。价格由用例一条一条推。
 */
const { code, env } = stackFromEnv();

/** 契约样例里的价格；用例结束后推回去，不影响后面的用例文件。 */
const FIXTURE_PRICE = 97_412.5;
const START_PRICE = 97_400;
/** 等「不该发生的事」留够这么久。 */
const QUIET_SETTLE_MS = 2_000;
/** 与 APP_CONFIG.terminal.price.staleMs 相同：两条价格隔得更久才算断过。 */
const GAP_MS = 10_000;
const RECONNECT_TIMEOUT_MS = 45_000;
const NARROW_VIEWPORT = { width: 375, height: 812 };

/**
 * 「断网」只拦新请求，掐不断已经连着的推送。这里记下页面开的推送连接，断网时由用例当成断线报给页面；
 * 之后的重连、失败与恢复都是真实的。
 */
const TRACK_STREAMS_SCRIPT = `
window.__streams = [];
const NativeEventSource = window.EventSource;
window.EventSource = class extends NativeEventSource {
  constructor(url) { super(url); window.__streams.push(this); }
};
`;
const DROP_STREAMS = `window.__streams.splice(0).forEach((stream) => { stream.close(); stream.onerror(new Event("error")); })`;

const entry = (page: Page): Locator => page.getByRole("button", { name: /^到价提醒/ });
const drawer = (page: Page): Locator => page.getByRole("dialog", { name: "到价提醒" });
const notice = (page: Page): Locator => page.getByRole("alert", { name: "到价" });

async function addAlerts(page: Page, ...targets: readonly number[]): Promise<void> {
  await entry(page).click();
  for (const target of targets) {
    await drawer(page).getByRole("textbox", { name: "提醒价位（美元）" }).fill(String(target));
    await drawer(page).getByRole("button", { name: "添加" }).click();
  }
  await expect(drawer(page).getByRole("list", { name: "等待中" }).getByRole("listitem")).toHaveCount(targets.length);
}

/** 页面上显示的现价已经是刚推的那条。 */
async function expectPrice(page: Page, price: string): Promise<void> {
  await expect(page.getByTestId("live-price")).toHaveText(price);
}

test.beforeEach(async ({ context }) => {
  await context.addInitScript({ content: RECORD_SCRIPT + TRACK_STREAMS_SCRIPT });
  await pushPrice(env, START_PRICE);
});

test.afterAll(async () => {
  await pushPrice(env, FIXTURE_PRICE);
});

test("在现价旁设价位：到价时停在妖币页也提醒，只提醒一次，之后写明什么时候、当时什么价", async ({ page }, testInfo) => {
  await openTerminal(page, code);
  await expectPrice(page, "97,400.00");
  await addAlerts(page, 97_500, 90_000);
  await expect(drawer(page)).toContainText("只在本站页面打开时工作");
  await expect(drawer(page)).toContainText("到价时只在页面右下角显示");
  await page.screenshot({ path: testInfo.outputPath("price-alert-drawer.png") });
  await drawer(page).getByRole("switch", { name: "浏览器通知" }).click();
  await expect.poll(() => titles(page)).toEqual(["通知已开启"]);
  await drawer(page).getByRole("button", { name: "关闭" }).click();
  await expect(entry(page)).toHaveText("到价提醒 2");

  await page.getByRole("link", { name: "妖币雷达" }).click();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  await pushPrice(env, 97_510);
  await expect(notice(page)).toContainText("BTC 涨到 97,500");
  await expect(notice(page)).toContainText("触发，当时 97,510.00");
  await page.screenshot({ path: testInfo.outputPath("price-alert-notice.png") });
  await expect.poll(() => titles(page)).toEqual(["通知已开启", "到价提醒 · BTC 涨到 97,500"]);

  await notice(page).getByRole("button", { name: "知道了" }).click();
  await pushPrice(env, START_PRICE);
  await pushPrice(env, 97_600);
  await page.waitForTimeout(QUIET_SETTLE_MS);
  await expect(notice(page)).toHaveCount(0);
  expect(await titles(page)).toHaveLength(2);

  await page.reload();
  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect(entry(page)).toHaveText("到价提醒 1");
  await entry(page).click();
  await expect(drawer(page).getByRole("list", { name: "已触发" })).toContainText("当时 97,510.00");
  await page.screenshot({ path: testInfo.outputPath("price-alert-fired.png") });
  await drawer(page).getByRole("button", { name: "关闭" }).click();
  await logout(page);
});

test("从梯度图条目设提醒：两个标签页一致，到价只响一声，一边点「知道了」两边都收起", async ({ page, context }, testInfo) => {
  await openTerminal(page, code);
  await expectPrice(page, "97,400.00");
  const ladder = card(page, "价格梯度图");
  const chip = ladder.getByRole("button", { name: /^现货卖墙，98,500/ });
  await chip.click();
  await ladder.getByRole("button", { name: "到 98,500 提醒我" }).click();
  await expect(ladder).toContainText("已设：涨到 98,500 时提醒一次");
  await ladder.locator(".ldetail").screenshot({ path: testInfo.outputPath("price-alert-ladder.png") });
  await expect(entry(page)).toHaveText("到价提醒 1");
  const sound = card(page, "哨兵").getByRole("switch", { name: "提示音" });
  await sound.click();
  await expect(sound).toHaveAttribute("aria-checked", "true");

  const other = await context.newPage();
  await other.goto("/terminal");
  await expect(entry(other)).toHaveText("到价提醒 1");
  await other.getByRole("heading", { name: "BTC 终端" }).click();
  await expectPrice(other, "97,400.00");

  const before = (await tones(page)) + (await tones(other));
  await pushPrice(env, 98_600);
  await expect(notice(page)).toContainText("BTC 涨到 98,500 · 现货卖墙");
  await expect(notice(other)).toContainText("BTC 涨到 98,500 · 现货卖墙");
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect((await tones(page)) + (await tones(other)) - before).toBe(TONES_PER_BEEP);

  await notice(other).getByRole("button", { name: "知道了" }).click();
  await expect(notice(page)).toHaveCount(0);
  await other.close();
  await logout(page);
});

test("断线期间、关掉页面期间越过的价位：恢复后补上并注明", async ({ page, context }, testInfo) => {
  await openTerminal(page, code);
  await expectPrice(page, "97,400.00");
  await addAlerts(page, 97_500, 99_000);
  await drawer(page).getByRole("button", { name: "关闭" }).click();

  await context.setOffline(true);
  await page.evaluate(DROP_STREAMS);
  await expect(page.getByRole("banner")).toContainText("重连中");
  await page.waitForTimeout(GAP_MS);
  await pushPrice(env, 98_000);
  await expect(notice(page)).toHaveCount(0);
  await context.setOffline(false);
  await expect(notice(page)).toContainText("BTC 涨到 97,500", { timeout: RECONNECT_TIMEOUT_MS });
  await expect(notice(page)).toContainText(/中间有 \d+ (秒|分钟)没收到价格，恢复时已经越过/);
  await page.screenshot({ path: testInfo.outputPath("price-alert-gap.png") });
  await notice(page).getByRole("button", { name: "知道了" }).click();

  const reopened = await context.newPage();
  await page.close();
  await pushPrice(env, 99_500);
  await reopened.goto("/squeeze");
  await expect(notice(reopened)).toContainText("BTC 涨到 99,000");
  await expect(notice(reopened)).toContainText("打开页面时已经越过");
  await logout(reopened);
});

test("历史回放时设不了；窄屏（375px）下抽屉、提示与梯度图明细都放得下", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await openTerminal(page, code);
  await expectPrice(page, "97,400.00");
  await addAlerts(page, 97_500, 90_000);
  await page.screenshot({ path: testInfo.outputPath("price-alert-drawer-375.png") });
  const overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth";
  expect(await page.evaluate<number>(overflow)).toBeLessThanOrEqual(0);
  await drawer(page).getByRole("button", { name: "关闭" }).click();

  const ladder = card(page, "价格梯度图");
  const chip = ladder.locator(".lrow__cell--upcoming button.lchip").first();
  await chip.scrollIntoViewIfNeeded();
  await chip.click();
  const set = ladder.getByRole("button", { name: /提醒我$/ });
  await expect(set).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath("price-alert-ladder-375.png") });

  await pushPrice(env, 97_510);
  await expect(notice(page)).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: testInfo.outputPath("price-alert-notice-375.png") });
  expect(await page.evaluate<number>(overflow)).toBeLessThanOrEqual(0);
  await notice(page).getByRole("button", { name: "知道了" }).click();

  await page.getByRole("button", { name: "回放", exact: true }).click();
  await expect(page.getByRole("region", { name: "历史回放" })).toBeVisible();
  await expect(entry(page)).toBeDisabled();
  await page.getByRole("button", { name: "回到实时" }).click();
  await expect(entry(page)).toBeEnabled();
  await logout(page);
});
