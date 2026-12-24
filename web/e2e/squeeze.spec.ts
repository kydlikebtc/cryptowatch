import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Browser, BrowserContext, Page } from "@playwright/test";

import { expectNoSideScroll } from "./p4Page.ts";
import { FIXTURES_DIR, listSessionIds, relayAdmin, replayFixtures, stackFromEnv } from "./stack.ts";

/** 夹具节奏 600s：延迟阈值 1.5× = 900s，过期阈值 3× = 1800s；取两个阈值之间与之上的年龄。 */
interface FixtureEnvelope {
  readonly cadence_s: number;
  readonly payload: { readonly candidates: readonly { readonly sym: string }[] };
}
const FIXTURE = JSON.parse(
  readFileSync(path.join(FIXTURES_DIR, "squeeze.envelope.json"), "utf8"),
) as FixtureEnvelope;
const DELAYED_AGE_S = Math.round(FIXTURE.cadence_s * 2);
const STALE_AGE_S = Math.round(FIXTURE.cadence_s * 4);
/** 前端每 15s 重算一次块年龄，告警的出现 / 消失最多滞后这么久，再留余量。 */
const ALERT_TIMEOUT_MS = 30_000;
/** 大于中继的活跃刷新节流（e2e 栈里是 1s），保证「最久未活跃」可区分。 */
const IDLE_GAP_MS = 2_500;
const DEVICES_TITLE = "当前在线设备数 / 设备上限";
/** 命中条件筛选里的一项，写法由规则阈值生成（f4.basis）。 */
const BASIS_HIT = "基差 ≤ −0.35%";
/** 回放用的旧快照的年龄，秒。 */
const REPLAY_AGE_S = 300;
const NARROW_VIEWPORT = { width: 390, height: 844 } as const;

const { code, env } = stackFromEnv();

function firstSym(): string {
  const sym = FIXTURE.payload.candidates[0]?.sym;
  if (!sym) throw new Error("夹具里没有候选");
  return sym;
}

async function expectSqueezeData(page: Page): Promise<void> {
  await expect(page).toHaveURL(/\/squeeze$/);
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  await expect(page.getByRole("link", { name: firstSym(), exact: true }).first()).toBeVisible();
}

async function loginWithForm(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("订阅码").fill(code);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expectSqueezeData(page);
}

async function logout(page: Page): Promise<void> {
  await page.getByRole("button", { name: "退出", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText("已退出登录。")).toBeVisible();
}

async function newLoggedInPage(browser: Browser): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await loginWithForm(page);
  return { context, page };
}

test.describe.configure({ mode: "serial" });

test("未登录访问被带到登录页，错误的订阅码被拒绝", async ({ page }) => {
  await page.goto("/squeeze");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("订阅码").fill("E2E-0000-0000");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);
});

test("登录后看到妖币页数据与设备 1/3，退出后会话失效", async ({ page }) => {
  const cspViolations: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) cspViolations.push(message.text());
  });

  await loginWithForm(page);
  await expect(page.getByTitle(DEVICES_TITLE)).toContainText("1/3");
  await expect(page.getByText("端到端")).toBeVisible();
  await expect(page.getByText("仅供研究，不构成投资建议")).toBeVisible();
  await expect(page.getByTestId("health-banner")).not.toContainText("数据延迟");
  expect(cspViolations).toEqual([]);

  await logout(page);
  expect((await page.request.get("/api/me")).status()).toBe(401);
  await page.goto("/squeeze");
  await expect(page).toHaveURL(/\/login$/);
});

test("带码链接自动登录，地址栏与请求地址里都不留订阅码", async ({ page }) => {
  const requestUrls: string[] = [];
  page.on("request", (request) => requestUrls.push(request.url()));

  await page.goto(`/#code=${code}`);
  await expectSqueezeData(page);
  expect(page.url()).not.toContain(code);
  expect(page.url()).not.toContain("#code");
  expect(new URL(page.url()).hash).toBe("");
  expect(requestUrls.filter((url) => url.includes(code))).toEqual([]);
  await expect(page.getByTitle(DEVICES_TITLE)).toContainText("1/3");

  await logout(page);
});

test("已登录时打开带码链接：先询问是否切换，选择保持后会话不变", async ({ page, context }) => {
  await loginWithForm(page);
  const sessionsBefore = await listSessionIds(env);

  // 同一个浏览器（同一份 Cookie）里另开一个标签页打开带码链接。
  const second = await context.newPage();
  await second.goto(`/#code=${code}`);
  const prompt = second.getByRole("region", { name: "切换订阅" });
  await expect(prompt).toBeVisible();
  await expect(prompt).toContainText("当前已登录为");
  expect(new URL(second.url()).hash).toBe("");
  expect(await listSessionIds(env)).toEqual(sessionsBefore);

  await prompt.getByRole("button", { name: "保持当前登录" }).click();
  await expect(prompt).toHaveCount(0);
  await expectSqueezeData(second);
  expect(await listSessionIds(env)).toEqual(sessionsBefore);
  await second.close();

  await logout(page);
});

test("第 4 台设备登录时，最久未活跃的设备被踢并回到登录页", async ({ browser }) => {
  const first = await newLoggedInPage(browser);
  const idle = await newLoggedInPage(browser);
  const third = await newLoggedInPage(browser);
  await expect(third.page.getByTitle(DEVICES_TITLE)).toContainText("3/3");

  // idle 离开页面（不再有请求与事件流）；另外两台保持在线并各自再活跃一次。
  // 注意 idle 既不是最早登录的，也不是最晚登录的：能区分「最久未活跃」与「最早登录」。
  await idle.page.goto("about:blank");
  await first.page.waitForTimeout(IDLE_GAP_MS);
  await first.page.reload();
  await expectSqueezeData(first.page);
  await third.page.reload();
  await expectSqueezeData(third.page);

  const fourth = await newLoggedInPage(browser);
  await expect(fourth.page.getByTitle(DEVICES_TITLE)).toContainText("3/3");

  await idle.page.goto("/squeeze");
  await expect(idle.page).toHaveURL(/\/login$/);
  expect((await idle.page.request.get("/api/me")).status()).toBe(401);

  for (const kept of [first, third]) {
    await kept.page.reload();
    await expectSqueezeData(kept.page);
    await expect(kept.page.getByTitle(DEVICES_TITLE)).toContainText("3/3");
  }

  for (const session of [first, third, fourth]) await logout(session.page);
  for (const session of [first, idle, third, fourth]) await session.context.close();
});

test("在线会话被管理端踢掉后，页面自动回到登录页并提示会话失效", async ({ page }) => {
  await loginWithForm(page);
  const ids = await listSessionIds(env);
  expect(ids).toHaveLength(1);

  await relayAdmin(env, ["sessions", "kick", String(ids[0])]);

  // 不刷新页面：中继在下一次心跳发现会话失效并断流，前端补拉时收到 401。
  await expect(page).toHaveURL(/\/login$/, { timeout: ALERT_TIMEOUT_MS });
  await expect(page.getByText("会话已失效")).toBeVisible();
});

test("停止推送后出现「数据延迟」「数据过期」告警，恢复推送后消失", async ({ page }) => {
  await loginWithForm(page);
  const banner = page.getByTestId("health-banner");
  await expect(banner).not.toContainText("数据延迟");

  await replayFixtures(env, DELAYED_AGE_S);
  await expect(banner).toContainText("妖币雷达 · 数据延迟", { timeout: ALERT_TIMEOUT_MS });

  await replayFixtures(env, STALE_AGE_S);
  await expect(banner).toContainText("妖币雷达 · 数据过期", { timeout: ALERT_TIMEOUT_MS });

  await replayFixtures(env);
  await expect(banner).not.toContainText("数据过期", { timeout: ALERT_TIMEOUT_MS });
  await expect(banner).not.toContainText("数据延迟");

  await logout(page);
});

test("筛选跨刷新仍在：总榜写明隐藏了几个，一键清掉；搜索框不记", async ({ page }) => {
  await loginWithForm(page);
  const total = FIXTURE.payload.candidates.length;
  const board = page.getByRole("region", { name: "筛选总榜" });
  const hit = board.getByRole("combobox", { name: "命中条件" });
  await board.getByRole("searchbox").fill(firstSym());
  await hit.selectOption({ label: BASIS_HIT });
  await board.getByRole("searchbox").fill("");
  await expect(board).toContainText(/筛选隐藏了 \d+ 个/);

  await page.reload();
  await expect(hit.locator("option:checked")).toHaveText(BASIS_HIT);
  await expect(board.getByRole("searchbox")).toHaveValue("");
  await expect(board).toContainText(/筛选隐藏了 \d+ 个/);

  await board.getByRole("button", { name: "清除筛选" }).click();
  await expect(board).toContainText(`${total} / ${total}`);
  await expect(board).not.toContainText("筛选隐藏了");
  await page.reload();
  await expect(board).toContainText(`${total} / ${total}`);

  await logout(page);
});

test("妖币页写明停留多久、由哪个阶段进入、窗口为什么没有收益，阶段表现可切统计期", async ({ page }) => {
  await replayFixtures(env);
  await loginWithForm(page);
  const board = page.getByRole("region", { name: "筛选总榜" });
  await expect(board.getByText(/^已 \d+ (分钟|小时|天)$/).first()).toBeVisible();

  const review = page.getByRole("region", { name: "复盘与规则" });
  await expect(review.getByText(/^由.+进入$/).first()).toBeVisible();
  await expect(review.getByText("未到期").first()).toBeVisible();
  await expect(review.getByText("无法回填").first()).toBeVisible();
  await expect(review.getByText("样本不足").first()).toBeVisible();
  await review.getByText("近 7 日", { exact: true }).click();
  await expect(review.getByRole("radio", { name: "近 7 日", exact: true })).toBeChecked();
  await expect(review.getByRole("table", { name: "近 7 日阶段表现" })).toBeVisible();

  await logout(page);
});

test("从妖币页页头进入回放：地址带时刻、横幅说明，回到实时后重新接上推送", async ({ page }, testInfo) => {
  // 进入回放时时刻向下取整到分钟，先归档一份几分钟前的，保证那一刻有快照可看。
  await replayFixtures(env, REPLAY_AGE_S);
  await replayFixtures(env);
  await loginWithForm(page);

  await page.getByRole("button", { name: "回放", exact: true }).click();
  await expect(page).toHaveURL(/\/squeeze\?at=\d+$/);
  const bar = page.getByRole("region", { name: "历史回放" });
  await expect(bar).toContainText("回放中");
  await expect(page.getByRole("link", { name: firstSym(), exact: true }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "回放", exact: true })).toHaveCount(0);

  await page.screenshot({ path: testInfo.outputPath("squeeze-replay-wide.png") });
  await page.setViewportSize(NARROW_VIEWPORT);
  await expectNoSideScroll(page);
  await page.screenshot({ path: testInfo.outputPath("squeeze-replay-390.png") });

  const requested: string[] = [];
  page.on("request", (request) => requested.push(new URL(request.url()).pathname));
  await bar.getByRole("button", { name: "回到实时" }).click();
  await expect(bar).toHaveCount(0);
  await expectSqueezeData(page);
  await expect.poll(() => requested.some((name) => name.startsWith("/api/stream"))).toBe(true);

  await logout(page);
});
