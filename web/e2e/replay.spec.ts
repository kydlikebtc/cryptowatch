import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { replayChain } from "./chainStack.ts";
import { expectNoSideScroll, scoreCard } from "./p4Page.ts";
import { p4BaseUrl, publishP4, startP4Stack } from "./p4Stack.ts";
import { replayMarket } from "./stack.ts";
import type { Stack } from "./stack.ts";
import { card, logout, openTerminal } from "./terminalPage.ts";

/**
 * 历史快照回放：真实中继的归档 + 回放接口。归档里预先放好三个时刻的快照：
 * - EARLIER（上上个小时的 30 分）：只有行情侧的块，相当于链上服务与 P4 上线之前；
 * - EARLY（上个小时的 30 分）：链上的各块与 P4 的块也有了，评分是 −38；
 * - 现在：评分是 +38。
 * 时刻锚在半点上：按 1 小时步长走会落到整点，不会正好撞上某一份快照。
 */
const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const EARLY_MS = Date.now() - (Date.now() % HOUR_MS) - 30 * MINUTE_MS;
const EARLIER_MS = EARLY_MS - HOUR_MS;
/** 看的时刻比快照晚一点：60 秒节奏的块此时还算新鲜。 */
const AT_MS = EARLY_MS + MINUTE_MS;
/**
 * 疑似拐点与宏观这两块，行情侧（未接入态）和 P4（可用态）都会推，回放取生成时刻更晚的那份。
 * 生成时刻里含造数进程的启动耗时，同一时刻推两份先后不定，所以让行情侧那份早 10 秒。
 */
const MARKET_LEAD_S = 10;
const LIVE_API = /^\/api\/(blocks\/|stream|price)/;
const NARROW_VIEWPORT = { width: 375, height: 812 } as const;
/** 等这么久再断言「没有发出实时请求」。 */
const SETTLE_MS = 3_000;

let stack: Stack;

test.use({ baseURL: p4BaseUrl() });
test.describe.configure({ mode: "serial" });

/** 向下取整：快照只会落在这个时刻之后，不会退到前一分钟里去。 */
function ageOf(ms: number): number {
  return Math.floor((Date.now() - ms) / 1000);
}

test.beforeAll(async () => {
  stack = await startP4Stack();
  await replayMarket(stack.env, { ageS: ageOf(EARLIER_MS) });
  await replayMarket(stack.env, { ageS: ageOf(EARLY_MS) + MARKET_LEAD_S });
  await replayChain(stack.env, { ageS: ageOf(EARLY_MS) });
  await publishP4(stack.env, { ageS: ageOf(EARLY_MS), mirrorScore: true });
  await replayMarket(stack.env, { prices: 1 });
  await publishP4(stack.env);
});
test.afterAll(async () => {
  await stack.stop();
});

function bar(page: Page): Locator {
  return page.getByRole("region", { name: "历史回放" });
}
function magnet(page: Page): Locator {
  return page.getByRole("group", { name: "HL 清算磁力" });
}
function beijing(ms: number): string {
  return new Date(ms + 8 * HOUR_MS).toISOString().slice(0, 16).replace("T", " ");
}
/** 记下之后发出的接口请求路径。 */
function recordApi(page: Page): string[] {
  const paths: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/api/")) paths.push(pathname);
  });
  return paths;
}

test("打开带时刻的地址：横幅说明是哪一刻，卡片是当时的内容，且不碰任何实时接口", async ({ page }, testInfo) => {
  await openTerminal(page, stack.code);
  await expect(scoreCard(page)).toContainText("+38");

  // 先离开实时页再记：Firefox 换页时先断掉旧页面的推送，旧页面会当成断线补拉一遍，那不是回放页发的。
  await page.goto("about:blank");
  const requested = recordApi(page);
  await page.goto(`/terminal?at=${AT_MS}`);
  await expect(bar(page)).toContainText(`回放中 · ${beijing(AT_MS)}（北京时间）`);
  await expect(bar(page)).toContainText("这是当时页面显示的内容，不是按当前规则重算的结果");
  await expect(scoreCard(page)).toContainText("−38");
  await expect(scoreCard(page)).toContainText("偏空");
  await expect(card(page, "三级拐点").getByTestId("suspect-model")).toHaveCount(4);
  await expect(card(page, "资金费率").getByRole("row")).toHaveCount(5);
  await expect(magnet(page)).toContainText("覆盖率");
  await expect(card(page, "主战区全景图").locator("canvas").first()).toBeVisible();
  // 年龄按回放时刻算：不会因为是旧快照就标过期。唯一的一处是宏观样例里本来就过期的条目。
  const aged = /数据过期|数据延迟/;
  await expect(card(page, "宏观").getByText(aged)).toHaveCount(1);
  await expect(page.getByText(aged)).toHaveCount(1);
  await expect(page.getByRole("button", { name: "回放", exact: true })).toHaveCount(0);
  await expect(page.getByRole("banner")).toContainText("回放中 · 实时已暂停");
  await expect(card(page, "哨兵").getByRole("switch", { name: "提示音" })).toBeDisabled();
  // 手机尺寸下整页有两万多像素高，按两倍像素截会超过 WebKit 单边 32767 的上限。
  await page.screenshot({ path: testInfo.outputPath("replay-wide.png"), fullPage: true, scale: "css" });

  await page.waitForTimeout(SETTLE_MS);
  expect(requested.filter((name) => LIVE_API.test(name))).toEqual([]);
  expect(requested).toContain("/api/history/index");
  expect(requested).toContain("/api/history/score");
  await logout(page);
});

test("前一格到链上与 P4 上线之前：缺的块逐一说明，其余照常；后一格又回来；回到实时恢复推送", async ({ page }) => {
  await openTerminal(page, stack.code);
  await page.goto(`/terminal?at=${AT_MS}`);
  await expect(scoreCard(page)).toContainText("−38");

  await bar(page).getByRole("combobox", { name: "步长" }).selectOption({ label: "1 小时" });
  await bar(page).getByRole("button", { name: "前一格" }).click();
  await expect(bar(page)).toContainText(/该时刻没有快照：.*综合评分.*哨兵体检.*HL 持仓层.*链上哨兵/);
  await expect(scoreCard(page)).toContainText("该时刻没有评分的快照");
  await expect(magnet(page)).toContainText("该时刻没有快照");
  await expect(card(page, "价格梯度图").getByRole("note")).toContainText("链上侧在该时刻没有快照");
  await expect(page.getByText(/还没有推送|尚未推送/)).toHaveCount(0);
  await expect(card(page, "资金费率").getByRole("row")).toHaveCount(5);
  await expect(card(page, "三级拐点").getByTestId("pivot-suspected")).toBeVisible();

  await bar(page).getByRole("button", { name: "后一格" }).click();
  await expect(scoreCard(page)).toContainText("−38");
  await expect(bar(page)).not.toContainText("该时刻没有快照");

  // 「快照明细」给出每个块实际用的是哪一份。
  await bar(page).getByText("快照明细").click();
  await expect(bar(page).getByRole("row", { name: /综合评分/ })).toContainText(beijing(EARLY_MS).slice(5));

  const requested = recordApi(page);
  await bar(page).getByRole("button", { name: "回到实时" }).click();
  await expect(bar(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/terminal$/);
  await expect(scoreCard(page)).toContainText("+38");
  await expect.poll(() => requested.some((name) => name.startsWith("/api/stream"))).toBe(true);
  await logout(page);
});

test("从页头进入回放，浏览器后退就回到实时", async ({ page }) => {
  await openTerminal(page, stack.code);
  await page.getByRole("button", { name: "回放", exact: true }).click();
  await expect(page).toHaveURL(/\/terminal\?at=\d+$/);
  await expect(bar(page)).toContainText("回放中");
  await expect(card(page, "资金费率").getByRole("row")).toHaveCount(5);
  await page.goBack();
  await expect(bar(page)).toHaveCount(0);
  await expect(scoreCard(page)).toContainText("+38");
  await logout(page);
});

test("窄屏（375px）：横幅与「回到实时」一直留在顶上，不撑出横向滚动", async ({ page }, testInfo) => {
  await page.setViewportSize(NARROW_VIEWPORT);
  await openTerminal(page, stack.code);
  await page.goto(`/terminal?at=${AT_MS}`);
  await expect(scoreCard(page)).toContainText("−38");
  await card(page, "宏观").scrollIntoViewIfNeeded();
  const exit = bar(page).getByRole("button", { name: "回到实时" });
  await expect(exit).toBeInViewport();
  await expectNoSideScroll(page);
  await page.screenshot({ path: testInfo.outputPath("replay-375.png") });
  await exit.click();
  await expect(bar(page)).toHaveCount(0);
  await logout(page);
});
