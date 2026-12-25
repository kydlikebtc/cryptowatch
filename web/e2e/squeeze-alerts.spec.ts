import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import {
  DROP_STREAMS,
  RECORD_SCRIPT,
  TONES_PER_BEEP,
  TRACK_STREAMS_SCRIPT,
  canPlaySound,
  titles,
  tones,
} from "./alertRecorder.ts";
import { expectNoSideScroll } from "./p4Page.ts";
import { igniteLabel, publishIgnition } from "./squeezeRound.ts";
import { replayFixtures, stackFromEnv } from "./stack.ts";
import { logout, openTerminal, trackViolations } from "./terminalPage.ts";

/**
 * 妖币提醒：默认关、离开妖币页也提醒、几个标签页只响一声只弹一条、断线期间错过的恢复后补一次；
 * 顺带核对 service worker 只在要弹通知时才装，装上之后也不缓存、不经手任何请求。
 */
const { code, env } = stackFromEnv();

/** 等「不该发生的事」留够这么久。 */
const QUIET_SETTLE_MS = 2_000;
const RECONNECT_TIMEOUT_MS = 45_000;
const NARROW_VIEWPORT = { width: 375, height: 812 };
const WORKER_COUNT = "navigator.serviceWorker.getRegistrations().then((all) => all.length)";
const CACHE_NAMES = "caches.keys()";

const entry = (page: Page): Locator => page.getByRole("button", { name: /^妖币提醒/ });
const drawer = (page: Page): Locator => page.getByRole("dialog", { name: "妖币提醒" });
const IGNITE_LABEL = igniteLabel();
const ignited = (sym: string): RegExp => new RegExp(`^${sym}（.+） 进入${IGNITE_LABEL}`);

async function openSqueeze(page: Page): Promise<void> {
  await page.getByRole("link", { name: "妖币雷达" }).click();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
}

/** 在妖币页打开总开关和给定的输出开关，再关上抽屉。 */
async function turnOn(page: Page, ...outlets: readonly string[]): Promise<void> {
  await openSqueeze(page);
  await entry(page).click();
  for (const name of ["妖币提醒", ...outlets]) {
    const toggle = drawer(page).getByRole("switch", { name });
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-checked", "true");
  }
  await drawer(page).getByRole("button", { name: "关闭" }).click();
  await expect(entry(page)).toHaveText("妖币提醒 开");
}

test.beforeEach(async ({ context }) => {
  await context.addInitScript({ content: RECORD_SCRIPT + TRACK_STREAMS_SCRIPT });
  await replayFixtures(env);
});

test.afterAll(async () => {
  await replayFixtures(env);
});

test("默认关：换阶段不提醒，也不装 service worker", async ({ page }) => {
  await openTerminal(page, code);
  await openSqueeze(page);
  await expect(entry(page)).toHaveText("妖币提醒");
  await publishIgnition(env, "NOVA");
  await expect(page.getByRole("region", { name: "复盘与规则" })).toContainText("NOVA");
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(await titles(page)).toEqual([]);
  expect(await tones(page)).toBe(0);
  expect(await page.evaluate<number>(WORKER_COUNT)).toBe(0);
  await logout(page);
});

test("两个标签页同时开着、都不在妖币页：一次换阶段只响一声、只弹一条", async ({ page, context }, testInfo) => {
  // 放不出声音的机器上，通知那一半照样核对。
  const audible = await canPlaySound(page);
  if (!audible) testInfo.annotations.push({ type: "没有核对", description: "这台机器上的浏览器放不出声音" });
  await openTerminal(page, code);
  await turnOn(page, "提示音", "浏览器通知");
  await expect.poll(() => titles(page)).toEqual(["通知已开启"]);
  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect(page.getByRole("heading", { name: "BTC 终端" })).toBeVisible();

  const other = await context.newPage();
  await other.goto("/terminal");
  await other.getByRole("heading", { name: "BTC 终端" }).click();
  await expect(other.getByRole("banner").getByRole("button", { name: "提醒开" })).toBeVisible();
  // 后开的那个要先拿到一份数据当基线：等它与服务器对上，再发布新的一轮。
  await expect(other.getByRole("banner").getByText("实时", { exact: true })).toBeVisible();
  await page.waitForTimeout(QUIET_SETTLE_MS);

  const before = (await tones(page)) + (await tones(other));
  await publishIgnition(env, "NOVA");
  const alerts = async (): Promise<readonly string[]> =>
    [...(await titles(page)), ...(await titles(other))].filter((title) => title !== "通知已开启");
  await expect.poll(alerts).toEqual([expect.stringMatching(ignited("NOVA"))]);
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(await alerts()).toHaveLength(1);
  expect((await tones(page)) + (await tones(other)) - before).toBe(audible ? TONES_PER_BEEP : 0);

  await other.close();
  await logout(page);
});

test("断线期间换了阶段：恢复后补一次；整页刷新不重复", async ({ page, context }) => {
  await openTerminal(page, code);
  await turnOn(page, "浏览器通知");
  await expect.poll(() => titles(page)).toEqual(["通知已开启"]);

  await context.setOffline(true);
  await page.evaluate(DROP_STREAMS);
  await expect(page.getByRole("banner")).toContainText("重连中");
  await publishIgnition(env, "NOVA");
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(await titles(page)).toHaveLength(1);
  await context.setOffline(false);
  await expect
    .poll(() => titles(page), { timeout: RECONNECT_TIMEOUT_MS })
    .toEqual(["通知已开启", expect.stringMatching(ignited("NOVA"))]);

  // 刷新后记账从零开始：这一轮已经是基线，不该再弹。
  await page.reload();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(await titles(page)).toEqual([]);
  await logout(page);
});

test("打开通知后 service worker 装好：没有缓存，页面与数据仍直接来自服务器", async ({ page }) => {
  const cspViolations = await trackViolations(page);
  await openTerminal(page, code);
  await turnOn(page, "浏览器通知");
  await expect.poll(() => titles(page)).toEqual(["通知已开启"]);
  expect(await page.evaluate<number>(WORKER_COUNT)).toBe(1);

  const served: string[] = [];
  const fromWorker: string[] = [];
  page.on("response", (response) => {
    const { pathname } = new URL(response.url());
    served.push(pathname);
    if (response.fromServiceWorker()) fromWorker.push(pathname);
  });
  await page.reload();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  await expect.poll(() => served.some((name) => name.startsWith("/api/blocks/"))).toBe(true);
  expect(served).toContain("/squeeze");
  expect(fromWorker).toEqual([]);
  expect(await page.evaluate<readonly string[]>(CACHE_NAMES)).toEqual([]);
  expect(await cspViolations()).toEqual([]);

  // 脚本与清单每次都要重新核对，否则改了也没人拿得到。
  for (const name of ["/sw.js", "/manifest.json"]) {
    const response = await page.request.get(name);
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-cache");
  }
  await logout(page);
});

test("窄屏（375px）：抽屉放得下，能关注与取消关注标的", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await openTerminal(page, code);
  await openSqueeze(page);
  await expectNoSideScroll(page);
  await entry(page).click();
  await drawer(page).getByRole("textbox", { name: "标的代号" }).fill("zeph");
  await drawer(page).getByRole("button", { name: "关注", exact: true }).click();
  await expect(drawer(page).getByRole("list", { name: "关注的标的" })).toContainText("ZEPH");
  await expectNoSideScroll(page);
  await page.screenshot({ path: testInfo.outputPath("squeeze-alert-drawer-375.png") });
  await drawer(page).getByRole("button", { name: "不再关注 ZEPH" }).click();
  await expect(drawer(page).getByRole("list", { name: "关注的标的" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(drawer(page)).toHaveCount(0);
  await logout(page);
});
