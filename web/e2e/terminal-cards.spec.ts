import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { expectNoSideScroll } from "./p4Page.ts";
import { FIXTURES_DIR, replayMarket, stackFromEnv } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 卡片与顶栏上的提示：合计行缺了哪家、同一时段现货对合约、规则版本、记住筛选、标签页标题、
 * 临近到期、宏观倒计时、数据源异常。数据是契约样例；样例里没有的情形用 patchBlock 改接口的应答。
 */
interface Ladder {
  readonly payload: { readonly rule_version: string };
}
interface Health {
  readonly source: string;
  readonly ok: boolean;
  readonly last_ok_ms: number | null;
  readonly error: string | null;
}
type Payload = Readonly<Record<string, unknown>>;

const LADDER = JSON.parse(readFileSync(path.join(FIXTURES_DIR, "ladder.envelope.json"), "utf8")) as Ladder;
const NARROW_VIEWPORT = { width: 375, height: 812 } as const;
const MINUTE = 60_000;
/** 停推 10 秒后算价格延迟，标记每秒重算一次，再留余量。 */
const PRICE_STALE_TIMEOUT_MS = 30_000;
const HTTP_OK = 200;
/** 挂单墙一行约 26 像素高，折成两行在 45 像素以上。 */
const MAX_ONE_LINE_PX = 36;

const { code, env } = stackFromEnv();

/** 改一个块的接口应答；没有内容的应答（304 等）原样放行。 */
async function patchBlock(page: Page, block: string, change: (payload: Payload) => Payload): Promise<void> {
  await page.route(`**/api/blocks/${block}`, async (route) => {
    const response = await route.fetch();
    if (response.status() !== HTTP_OK) return route.fulfill({ response });
    const envelope = (await response.json()) as { readonly payload: Payload };
    return route.fulfill({ response, json: { ...envelope, payload: change(envelope.payload) } });
  });
}

test.describe.configure({ mode: "serial" });

test("合计行点名缺了哪家，同一时段的现货与合约并排，小字写着规则版本与告警口径", async ({ page }, testInfo) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page, code);

  const total = card(page, "全所 OI").getByRole("row").filter({ hasText: "全所合计" });
  await expect(total).toContainText("缺 币安币本位");
  await expect(total).toContainText("204.2K");

  const spot = card(page, "现货主动净买卖");
  const windows = spot.getByRole("table", { name: "同一时段：现货对合约" });
  await expect(windows.getByRole("row")).toHaveCount(4);
  await expect(windows.getByRole("row", { name: /近 1 小时/ })).toContainText("两边都在买");
  await expect(spot).toContainText("只算币安");

  await expect(card(page, "价格梯度图")).toContainText(`自定基线（${LADDER.payload.rule_version}）`);
  await expect(card(page, "永续基差")).toContainText("取较低的一档");
  await spot.screenshot({ path: testInfo.outputPath("spot-card.png") });
  await card(page, "全所 OI").screenshot({ path: testInfo.outputPath("oi-card.png") });
  await logout(page);
});

test("窄屏（375px）：挂单墙每条占一行，「持续 / 新」不会竖着折成两行", async ({ page }, testInfo) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page, code);
  await page.setViewportSize(NARROW_VIEWPORT);
  const rows = card(page, "现货主动净买卖").locator(".spot__list--walls .spot__row");
  await expect(rows.first()).toBeVisible();
  for (const row of await rows.all()) {
    expect((await row.boundingBox())?.height ?? Infinity).toBeLessThan(MAX_ONE_LINE_PX);
  }
  await expectNoSideScroll(page);
  await card(page, "现货主动净买卖").screenshot({ path: testInfo.outputPath("spot-card-375.png") });
  await logout(page);
});

test("梯度图记住关掉的类别：刷新后还在，写明藏了几类，一键恢复", async ({ page }, testInfo) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page, code);
  const ladder = card(page, "价格梯度图");
  const toggle = ladder.getByRole("group", { name: "类别开关" }).getByRole("button", { name: /现货挂单墙/ });
  await toggle.click();
  await ladder.getByRole("button", { name: "显示全部", exact: true }).click();

  await page.reload();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(ladder.getByRole("button", { name: "显示全部", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(ladder).toContainText("已隐藏 1 类");
  await ladder.screenshot({ path: testInfo.outputPath("ladder-hidden.png") });
  await ladder.getByRole("button", { name: "恢复", exact: true }).click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(ladder).not.toContainText("已隐藏");
  await logout(page);
});

test("标签页标题跟着现价走，停推后加「延迟」，退出后恢复；顶栏提示快到期", async ({ page }, testInfo) => {
  await openTerminal(page, code);
  await replayMarket(env, { prices: 2 });
  await expect(page).toHaveTitle(/^\d{2,3},\d{3} · 加密交易台$/);
  // 测试用的订阅码只有 1 天。
  await expect(page.getByText(/^还有 \d+ 小时到期$/)).toBeVisible();
  await page.locator(".topbar").screenshot({ path: testInfo.outputPath("topbar.png") });
  await expect(page).toHaveTitle(/^延迟 \d{2,3},\d{3} · 加密交易台$/, { timeout: PRICE_STALE_TIMEOUT_MS });
  await logout(page);
  await expect(page).toHaveTitle("加密交易台");
});

test("24 小时内有高重要度事件时 KPI 条出现倒计时，窄屏也放得下", async ({ page }, testInfo) => {
  await patchBlock(page, "macro", (payload) => ({
    ...payload,
    events: [
      {
        id: "e2e-fomc", kind: "fomc", title: "议息会议声明", ts_ms: Date.now() + 5 * 60 * MINUTE + 30_000,
        importance: "high", tentative: false, verified: false, verified_ms: null, source: "美联储",
      },
    ],
  }));
  await replayMarket(env, { prices: 1 });
  await openTerminal(page, code);
  const kpis = page.getByRole("region", { name: "关键指标" });
  const cell = kpis.getByRole("group", { name: "宏观倒计时" });
  await expect(cell).toContainText("5 小时 0 分");
  await expect(cell).toContainText("议息会议声明");
  await expect(cell).toContainText("未校验");
  await kpis.screenshot({ path: testInfo.outputPath("kpis-wide.png") });
  await page.setViewportSize(NARROW_VIEWPORT);
  await expectNoSideScroll(page);
  await kpis.screenshot({ path: testInfo.outputPath("kpis-375.png") });
  await logout(page);
});

test("一家数据源断开超过 5 分钟：标到用它的卡片上，没用它的不标", async ({ page }, testInfo) => {
  const downFor = 10 * MINUTE;
  await patchBlock(page, "market", (payload) => ({
    ...payload,
    data_health: (payload["data_health"] as readonly Health[]).map((row) =>
      row.source === "bybit.rest" ? { ...row, ok: false, last_ok_ms: Date.now() - downFor, error: "连接超时" } : row,
    ),
  }));
  await replayMarket(env, { prices: 1 });
  await openTerminal(page, code);
  const tag = /数据源异常：Bybit/;
  for (const name of ["资金费率", "全所 OI", "永续基差", "成交量分布 · 三线"]) {
    await expect(card(page, name).getByText(tag)).toBeVisible();
  }
  await expect(card(page, "宏观").getByText(tag)).toHaveCount(0);
  await expect(page.getByText(/^行情数据源异常/)).toBeVisible();
  await card(page, "全所 OI").screenshot({ path: testInfo.outputPath("source-tag.png") });
  await page.setViewportSize(NARROW_VIEWPORT);
  await expectNoSideScroll(page);
  await card(page, "全所 OI").screenshot({ path: testInfo.outputPath("source-tag-375.png") });
  await logout(page);
});
