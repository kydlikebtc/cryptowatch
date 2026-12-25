import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";

import { RECORD_SCRIPT, TONES_PER_BEEP, requireSound, titles, tones } from "./alertRecorder.ts";
import { FIXTURES_DIR, fixturesWithExtraSentinel, replayMarket, stackFromEnv } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 哨兵提醒：离开终端页也提醒、几个标签页只响一声、「重要」清单与记住筛选，以及页面在后台时少取数据。
 * 系统通知换成只记账的替身（真实的授权弹窗自动化点不到）；音频上下文与标签页锁用浏览器自己的，只数响了几个音。
 */
const { code, env } = stackFromEnv();

interface SentinelsFixture {
  readonly payload: {
    readonly events: readonly { readonly cat: string }[];
    readonly important: readonly { readonly cat: string }[];
    readonly counts_24h: readonly { readonly cat: string; readonly name: string }[];
  };
}
const SENTINELS = JSON.parse(
  readFileSync(path.join(FIXTURES_DIR, "sentinels.envelope.json"), "utf8"),
) as SentinelsFixture;
const { events: RECENT, important: IMPORTANT, counts_24h: COUNTS } = SENTINELS.payload;

/** 等「另一个标签页也收到了、但没有响」这类不会发生的事，留够这么久。 */
const QUIET_SETTLE_MS = 2_000;

/** 与 APP_CONFIG.sync.backgroundAfterMs 相同。 */
const BACKGROUND_AFTER_MS = 60_000;

/**
 * 「还没点过这个页面」：自动化工具在页面里执行脚本时会顺带算成一次用户手势，
 * 新开的标签页一上来就成了「点过」，这里把它盖回去；之后的点击仍是真实的。
 */
const UNTOUCHED_SCRIPT = `
Object.defineProperty(navigator, "userActivation", { value: { hasBeenActive: false, isActive: false } });
`;

/** 服务端多出一条刚发生的「注意」事件。 */
async function pushEvent(title: string): Promise<void> {
  const extra = await fixturesWithExtraSentinel(env, title);
  try {
    await replayMarket(env, { keepTimes: true, fixturesDir: extra.dir });
  } finally {
    await extra.remove();
  }
}

test.beforeEach(async ({ context }) => {
  await context.addInitScript({ content: RECORD_SCRIPT });
  // 用样例原样的时刻：事件 id 不变，页面才分得清哪一条是新来的。
  await replayMarket(env, { keepTimes: true });
});

test("打开通知先弹一条样例；停在妖币页时来了新事件照样弹，顶栏可以静音", async ({ page }, testInfo) => {
  await openTerminal(page, code);
  const notify = card(page, "哨兵").getByRole("switch", { name: "浏览器通知" });
  await notify.click();
  await expect(notify).toHaveAttribute("aria-checked", "true");
  // 通知交给 service worker 弹，第一次要等它装好。
  await expect.poll(() => titles(page)).toEqual(["通知已开启"]);

  await page.getByRole("link", { name: "妖币雷达" }).click();
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  const status = page.getByRole("banner").getByRole("button", { name: "提醒开" });
  await expect(status).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("topbar-alerts.png") });
  await pushEvent("离开终端页也要提醒");
  await expect.poll(() => titles(page)).toEqual(["通知已开启", "注意 · 离开终端页也要提醒"]);

  await status.click();
  await expect(page.getByRole("banner").getByRole("button", { name: "提醒已关" })).toBeVisible();
  await pushEvent("静音之后不该弹");
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(await titles(page)).toHaveLength(2);
  await logout(page);
});

test("两个标签页都开着提示音：只响一声；在一边关掉，另一边跟着关", async ({ page, context }, testInfo) => {
  await requireSound(page);
  await openTerminal(page, code);
  const sound = card(page, "哨兵").getByRole("switch", { name: "提示音" });
  await sound.click();
  await expect(sound).toHaveAttribute("aria-checked", "true");
  // 打开时试听一声；能出声就没有说明文字。
  expect(await tones(page)).toBe(TONES_PER_BEEP);
  await expect(page.getByText("点一下页面后才能出声")).toHaveCount(0);

  const other = await context.newPage();
  await other.addInitScript({ content: UNTOUCHED_SCRIPT });
  await other.goto("/squeeze");
  const hint = other.getByRole("banner").getByText("点一下页面后才能出声");
  await expect(hint).toBeVisible();
  await other.screenshot({ path: testInfo.outputPath("sound-locked.png") });
  await other.getByRole("heading", { name: "筛选总榜" }).click();
  await expect(hint).toHaveCount(0);

  await pushEvent("只该响一声");
  await expect.poll(async () => (await tones(page)) + (await tones(other))).toBe(TONES_PER_BEEP * 2);
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect([await tones(page), await tones(other)]).toEqual([TONES_PER_BEEP * 2, 0]);

  // 先响的那个标签页关掉后，另一个接上。
  await page.close();
  await pushEvent("换另一个标签页响");
  await expect.poll(() => tones(other)).toBe(TONES_PER_BEEP);

  const third = await context.newPage();
  await third.goto("/terminal");
  const thirdSound = card(third, "哨兵").getByRole("switch", { name: "提示音" });
  await expect(thirdSound).toHaveAttribute("aria-checked", "true");
  await other.getByRole("banner").getByRole("button", { name: "提醒开" }).click();
  await expect(thirdSound).toHaveAttribute("aria-checked", "false");
  await logout(third);
});

test("哨兵卡：「重要（24 小时）」单独一份清单；筛选刷新后还在，并能一键全部显示", async ({ page }, testInfo) => {
  await openTerminal(page, code);
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  const range = sentinels.getByRole("group", { name: "列表范围" });
  await expect(items).toHaveCount(RECENT.length);
  await expect(range).toContainText(`最近 ${RECENT.length}`);
  await range.getByText("重要（24 小时）").click();
  await expect(items).toHaveCount(IMPORTANT.length);
  await expect(range).toContainText(`重要（24 小时） ${IMPORTANT.length}`);

  const cat = COUNTS.find((count) => IMPORTANT.some((event) => event.cat === count.cat));
  if (!cat) throw new Error("夹具里没有重要事件");
  await sentinels.getByRole("group", { name: "类别筛选" }).getByRole("button", { name: cat.name }).click();
  const kept = IMPORTANT.filter((event) => event.cat !== cat.cat).length;
  await expect(items).toHaveCount(kept);

  await page.reload();
  await expect(items).toHaveCount(kept);
  await expect(sentinels).toContainText("已隐藏 1 类");
  await sentinels.scrollIntoViewIfNeeded();
  await sentinels.screenshot({ path: testInfo.outputPath("sentinel-important.png") });
  await sentinels.getByRole("button", { name: "全部显示" }).click();
  await expect(items).toHaveCount(IMPORTANT.length);
  await logout(page);
});

test("窄屏（375px）：顶栏的提醒状态与说明不撑出横向滚动", async ({ page, context }, testInfo) => {
  await context.addInitScript({
    content: `localStorage.setItem("cd.prefs.v1", JSON.stringify({ theme: "light", scale: 4, sentinelSound: true }));`,
  });
  await context.addInitScript({ content: UNTOUCHED_SCRIPT });
  await page.setViewportSize({ width: 375, height: 812 });
  // 登录要点按钮，会顺带解锁声音；登录后重新打开页面，回到「还没点过」。
  await openTerminal(page, code);
  await page.goto("/squeeze");
  await expect(page.getByRole("banner").getByText("点一下页面后才能出声")).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("topbar-narrow.png") });
  const overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth";
  expect(await page.evaluate<number>(overflow)).toBeLessThanOrEqual(0);
  await logout(page);
});

test("窄屏（375px）：通知权限没了、声音也还没解锁，顶栏两句都写，不撑出横向滚动，能点掉", async ({ page, context }, testInfo) => {
  const prefs = JSON.stringify({ theme: "light", scale: 4, sentinelSound: true, sentinelNotify: true });
  await context.addInitScript({
    content: `localStorage.setItem("cd.prefs.v1", ${JSON.stringify(prefs)});
window.Notification.permission = "denied";`,
  });
  await context.addInitScript({ content: UNTOUCHED_SCRIPT });
  await page.setViewportSize({ width: 375, height: 812 });
  await openTerminal(page, code);
  await page.goto("/squeeze");
  const top = page.getByRole("banner");
  const note = top.getByText("通知已关：没有权限");
  const close = top.getByRole("button", { name: "收起这句说明" });
  await expect(note).toBeInViewport({ ratio: 1 });
  await expect(close).toBeInViewport({ ratio: 1 });
  await expect(top.getByText("点一下页面后才能出声")).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("topbar-no-permission.png") });
  const overflow = "document.documentElement.scrollWidth - document.documentElement.clientWidth";
  expect(await page.evaluate<number>(overflow)).toBeLessThanOrEqual(0);
  await close.click();
  await expect(note).toHaveCount(0);
  await logout(page);
});

test("页面在后台满一分钟后不再取卡片数据，回来立刻恢复", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => {
    const match = /^\/api\/blocks\/([^/?]+)/.exec(new URL(request.url()).pathname);
    if (match?.[1] !== undefined) requested.push(match[1]);
  });
  const setVisibility = (state: "hidden" | "visible"): Promise<void> =>
    page.evaluate(`
      Object.defineProperty(document, "visibilityState", { configurable: true, value: "${state}" });
      document.dispatchEvent(new Event("visibilitychange"));
    `);
  await page.clock.install();
  await openTerminal(page, code);
  await expect(card(page, "资金费率").locator(".fresh__time")).toBeVisible();
  await setVisibility("hidden");
  await page.clock.runFor(BACKGROUND_AFTER_MS);

  // 后台期间来了新数据：推送通道照样广播，但页面不去取。
  requested.length = 0;
  await replayMarket(env, { prices: 1 });
  await page.waitForTimeout(QUIET_SETTLE_MS);
  expect(requested).toEqual([]);

  await setVisibility("visible");
  await expect.poll(() => requested.includes("market")).toBe(true);
  await expect(page.getByText("数据过期")).toHaveCount(0);
  await logout(page);
});
