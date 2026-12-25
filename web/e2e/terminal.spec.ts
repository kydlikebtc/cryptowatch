import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import { expectNoSideScroll } from "./p4Page.ts";
import { FIXTURES_DIR, fixturesWithExtraSentinel, replayMarket, stackFromEnv } from "./stack.ts";
import { card, logout, openTerminal as openTerminalWith, trackViolations } from "./terminalPage.ts";

/** 终端页用例：数据全部来自 `python -m market replay`（契约样例 + 确定性价格序列），不连交易所。 */
interface LadderFixture {
  readonly cadence_s: number;
  readonly payload: {
    readonly categories: readonly { readonly id: string; readonly name: string }[];
    readonly upcoming: readonly { readonly cat: string }[];
    readonly past: readonly { readonly cat: string }[];
  };
}
interface RangeFixture {
  readonly payload: {
    readonly wave: { readonly boosters: readonly unknown[]; readonly history: readonly unknown[] };
  };
}
interface PivotsFixture {
  readonly payload: { readonly levels: readonly { readonly confirmed: readonly unknown[] }[] };
}
interface SentinelsFixture {
  readonly payload: {
    readonly events: readonly { readonly cat: string; readonly dir: number }[];
    readonly counts_24h: readonly { readonly cat: string; readonly name: string }[];
  };
}
function fixture(block: string): unknown {
  return JSON.parse(readFileSync(path.join(FIXTURES_DIR, `${block}.envelope.json`), "utf8"));
}
const LADDER = fixture("ladder") as LadderFixture;
const RANGE = fixture("range") as RangeFixture;
const PIVOTS = fixture("pivots") as PivotsFixture;
const SENTINELS = fixture("sentinels") as SentinelsFixture;
/** 梯度图的全部条目：参考价位一侧 + 已发生一侧。 */
const LADDER_ITEMS = [...LADDER.payload.upcoming, ...LADDER.payload.past];
const PIVOT_GROUPS = ["小级别拐点", "中级别拐点", "大级别拐点"] as const;
/** 60 秒节奏的块：延迟阈值 1.5× = 90s，过期阈值 3× = 180s；取两个阈值之间与之上的年龄。 */
const DELAYED_AGE_S = Math.round(LADDER.cadence_s * 2);
const STALE_AGE_S = Math.round(LADDER.cadence_s * 4);
/** 前端每 15s 重算一次块年龄，标记的出现 / 消失最多滞后这么久，再留余量。 */
const ALERT_TIMEOUT_MS = 30_000;
/** 实时价序列：条数 × 间隔要长到足够观察到变化，推完后 10 秒无新价即「价格延迟」。 */
const LIVE_PRICES = 10;
const PRICE_INTERVAL_S = 1;
const PRICE_STALE_TIMEOUT_MS = 30_000;
const DERIVATIVE_CARDS = ["资金费率", "全所 OI", "现货主动净买卖", "永续基差"] as const;
/**
 * 「延迟 / 过期」只断言 derivatives 与 market 两个块的卡片：它们的 payload 里带时刻，回放倒退年龄后内容哈希会变。
 * ladder / structure 的样例 payload 不含（或只含按整天平移的）时刻，倒退两三分钟后内容完全相同，
 * 前端按「同内容只接受更新的生成时刻」处理，不会把时间往回拨——生产环境里生成时刻不会倒退，这是回放特有的情况。
 */
const AGED_CARDS = DERIVATIVE_CARDS;
/** 终端页读的块（P1 六个 + P2 三个 + P4 两个；链上服务的块见 chain.spec.ts）；妖币页一个都不该请求。 */
const TERMINAL_BLOCKS: readonly string[] = [
  "market", "derivatives", "structure", "options", "ladder", "macro", "range", "pivots", "sentinels",
  "score", "sentinel_stats",
];
/** 推完块之后等这么久再断言「没有发出请求」：事件流的广播是亚秒级的，留足余量。 */
const NO_REQUEST_SETTLE_MS = 3_000;
const EXTRA_EVENT_TITLE = "端到端新增事件";

const { code, env } = stackFromEnv();

function openTerminal(page: Page): Promise<void> {
  return openTerminalWith(page, code);
}

function categoryCount(id: string): number {
  return LADDER_ITEMS.filter((item) => item.cat === id).length;
}

test.describe.configure({ mode: "serial" });

test("终端页：KPI 与四卡有数据，实时价随推送变化，停推后显示「价格延迟」", async ({ page }) => {
  const cspViolations = await trackViolations(page);
  await replayMarket(env);
  await openTerminal(page);

  // KPI 条：各格都有值，没有占位卡（评分见 score.spec.ts，HL 清算磁力见 chain.spec.ts）。
  await expect(page.getByText("MA55 趋势滤网")).toBeVisible();
  await expect(page.getByText("期权波动率 DVOL")).toBeVisible();
  await expect(page.getByText("做市商 GEX / Flip")).toBeVisible();
  await expect(page.getByText("第 3–4 期")).toHaveCount(0);
  const livePrice = page.getByTestId("live-price");
  await expect(livePrice).toHaveText(/\d{1,3}(,\d{3})+/);

  // 衍生品四卡：各自读到了自己的块。
  await expect(card(page, "资金费率").getByRole("row")).toHaveCount(5);
  await expect(card(page, "全所 OI").getByRole("row")).toHaveCount(7);
  await expect(card(page, "全所 OI")).toContainText("全所合计");
  await expect(card(page, "现货主动净买卖")).toContainText("Coinbase");
  await expect(card(page, "永续基差")).toContainText("30 日 z 值");
  for (const name of DERIVATIVE_CARDS) {
    await expect(card(page, name)).not.toContainText("暂无数据");
    await expect(card(page, name)).not.toContainText("数据延迟");
  }

  // 实时价：边推边看，页面上先后出现过至少 3 个不同的价格，并标「实时」。
  const seen = new Set<string>();
  const pushing = replayMarket(env, { prices: LIVE_PRICES, priceIntervalS: PRICE_INTERVAL_S });
  await expect
    .poll(
      async () => {
        seen.add((await livePrice.textContent()) ?? "");
        return seen.size;
      },
      { timeout: LIVE_PRICES * PRICE_INTERVAL_S * 1000 + 5_000, intervals: [200] },
    )
    .toBeGreaterThanOrEqual(3);
  await expect(page.getByText("实时", { exact: true }).first()).toBeVisible();
  await pushing;

  // 停止推送：超过 10 秒没有新价，现价格与梯度图的现价行都标「价格延迟」。
  await expect(page.getByRole("status").filter({ hasText: "价格延迟" }).first()).toBeVisible({
    timeout: PRICE_STALE_TIMEOUT_MS,
  });
  expect(await cspViolations()).toEqual([]);

  await logout(page);
});

test("梯度图显示两侧条目，「显示全部」与类别开关生效", async ({ page }) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);
  const ladder = card(page, "价格梯度图");
  const meta = ladder.getByTestId("ladder-meta");
  await expect(ladder.locator("button.lchip").first()).toBeVisible();

  // 默认只画现价附近的条目（视野百分比来自数据）；切到「显示全部」后条数等于样例里两侧的总数。
  const showAll = ladder.getByRole("button", { name: "显示全部", exact: true });
  await expect(showAll).toHaveAttribute("aria-pressed", "false");
  await showAll.click();
  await expect(showAll).toHaveAttribute("aria-pressed", "true");
  await expect(meta).toContainText("全部价位");
  const total = LADDER_ITEMS.length;
  await expect(meta).toContainText(`${total} 条`);
  // 已发生一侧有自己的类别开关与条目列。
  expect(LADDER.payload.past.length).toBeGreaterThan(0);
  await expect(ladder.locator(".ladder__rows--past")).toBeVisible();

  const options = LADDER.payload.categories.find((category) => category.id === "options");
  if (!options) throw new Error("夹具里没有 options 类别");
  const toggle = ladder.getByRole("group", { name: "类别开关" }).getByRole("button", { name: options.name });
  const optionChips = ladder.locator("button.lchip", { hasText: /痛点|看涨墙|看跌墙|Gamma/ });
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(optionChips.first()).toBeVisible();

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(meta).toContainText(`${total - categoryCount("options")} 条`);
  await expect(optionChips).toHaveCount(0);

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(meta).toContainText(`${total} 条`);
  await expect(optionChips.first()).toBeVisible();

  // 点击条目固定明细，Esc 关闭。
  const chip = ladder.locator("button.lchip").first();
  await chip.click();
  await expect(ladder.getByRole("tooltip")).toBeVisible();
  await page.mouse.move(0, 0);
  await page.keyboard.press("Escape");
  await expect(ladder.getByRole("tooltip")).toHaveCount(0);

  await logout(page);
});

test("波段、箱体、拐点三卡与哨兵流有数据，哨兵筛选生效", async ({ page }) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);

  // 波段状态：六盏阶段灯、助推因子逐项列出，「波段历程」抽屉能开、Esc 能关。
  const wave = card(page, "波段状态");
  await expect(wave.getByRole("list", { name: "波段阶段" }).getByRole("listitem")).toHaveCount(6);
  await expect(wave.getByTestId("wave-now")).toBeVisible();
  await expect(wave.getByRole("list", { name: "助推因子" }).getByRole("listitem")).toHaveCount(
    RANGE.payload.wave.boosters.length,
  );
  await wave.getByRole("button", { name: /波段历程/ }).click();
  const drawer = page.getByRole("dialog", { name: "波段历程" });
  await expect(drawer.getByRole("row")).toHaveCount(RANGE.payload.wave.history.length + 1);
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveCount(0);

  // 箱体卡：样例里 4H 有箱体（五价位 + 表头），1H 没有箱体（显示已等待时长与前箱体）。
  const box4h = card(page, "4H 动态箱体");
  await expect(box4h.getByRole("table", { name: "4H 箱体五价位" }).getByRole("row")).toHaveCount(6);
  await expect(box4h.getByTestId("range-pos-4h")).toBeVisible();
  const box1h = card(page, "1H 动态箱体");
  await expect(box1h).toContainText("当前没有 1H 箱体");
  await expect(box1h.getByRole("group", { name: "前箱体" })).toBeVisible();

  // 三级拐点：三个级别各有已确认列表与未确认极值；疑似拐点只标期数。
  const pivots = card(page, "三级拐点");
  for (const [index, name] of PIVOT_GROUPS.entries()) {
    const group = pivots.getByRole("group", { name });
    const confirmed = PIVOTS.payload.levels[index]?.confirmed.length ?? 0;
    await expect(group.getByRole("list", { name: "已确认拐点" }).getByRole("listitem")).toHaveCount(confirmed);
  }
  await expect(pivots.getByTestId("pivot-suspected")).toContainText("第 5 期");

  // 哨兵流：条数与样例一致；方向、类别筛选后条数随之变化；两个提醒开关默认关。
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  const events = SENTINELS.payload.events;
  await expect(items).toHaveCount(events.length);
  for (const name of ["提示音", "浏览器通知"]) {
    await expect(sentinels.getByRole("switch", { name })).toHaveAttribute("aria-checked", "false");
  }
  // 单选框本身是视觉隐藏的，点它的文字面；限定在筛选条里，避免撞上事件行里的方向标记。
  const dirFilter = sentinels.getByRole("group", { name: "方向筛选" });
  await dirFilter.getByText("偏空", { exact: true }).click();
  await expect(items).toHaveCount(events.filter((event) => event.dir === -1).length);
  await dirFilter.getByText("全部", { exact: true }).click();
  await expect(items).toHaveCount(events.length);
  const first = SENTINELS.payload.counts_24h[0];
  if (!first) throw new Error("夹具里没有哨兵类别");
  const catToggle = sentinels.getByRole("group", { name: "类别筛选" }).getByRole("button", { name: first.name });
  await catToggle.click();
  await expect(catToggle).toHaveAttribute("aria-pressed", "false");
  await expect(items).toHaveCount(events.filter((event) => event.cat !== first.cat).length);
  await expect(sentinels.getByTestId("sentinel-meta")).toContainText(`/ ${events.length} 条`);

  await logout(page);
});

test("梯度图已发生一侧有条目：都落在已发生一列，读屏描述里带距今多久", async ({ page }) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);
  const ladder = card(page, "价格梯度图");
  const showAll = ladder.getByRole("button", { name: "显示全部", exact: true });
  await showAll.click();
  await expect(showAll).toHaveAttribute("aria-pressed", "true");

  // 每档每侧有条数上限，低优先级的会被折叠成「+N」：画出来的条数 + 折叠数 = 样例里已发生一侧的条数。
  const pastCells = ladder.locator(".lrow__cell--past");
  const pastChips = pastCells.locator("button.lchip");
  await expect(pastChips.first()).toBeVisible();
  const drawn = await pastChips.count();
  const folded = (await pastCells.locator(".lrow__more").allTextContents())
    .map((text) => Number(text.replace("+", "")))
    .reduce((sum, hidden) => sum + hidden, 0);
  expect(drawn + folded).toBe(LADDER.payload.past.length);
  // 已发生的条目带着发生时刻：读屏描述以「刚刚 / N 分钟前 / N 小时前 / N 天前」结尾；参考价位的没有。
  for (const chip of await pastChips.all()) {
    await expect(chip).toHaveAttribute("aria-label", /(刚刚|前)$/);
  }
  await expect(ladder.locator(".lrow__cell--upcoming button.lchip").first()).not.toHaveAttribute(
    "aria-label",
    /(刚刚|前)$/,
  );

  // 切回「只看附近」：只画视野以内的，已发生一侧的条数不会变多。
  await showAll.click();
  await expect(showAll).toHaveAttribute("aria-pressed", "false");
  expect(await pastChips.count()).toBeLessThanOrEqual(drawn);

  await logout(page);
});

test("推来带新事件的 sentinels 块：页面不刷新就多出一条并高亮，原有条目不受影响", async ({ page }) => {
  // 用样例原样的时刻回放：事件 id 由时刻算出，时刻不动 id 才不变，才分得清哪一条是新来的。
  await replayMarket(env, { keepTimes: true });
  await openTerminal(page);
  const sentinels = card(page, "哨兵");
  const items = sentinels.getByTestId("sentinel-item");
  const before = SENTINELS.payload.events.length;
  await expect(items).toHaveCount(before);
  await expect(sentinels.locator(".is-fresh")).toHaveCount(0);
  // 数整页加载的次数：页内的数据更新不会触发 load，整页刷新才会。
  let pageLoads = 0;
  page.on("load", () => {
    pageLoads += 1;
  });

  const extra = await fixturesWithExtraSentinel(env, EXTRA_EVENT_TITLE);
  try {
    await replayMarket(env, { keepTimes: true, fixturesDir: extra.dir });
  } finally {
    await extra.remove();
  }

  await expect(items).toHaveCount(before + 1);
  const fresh = sentinels.locator('[data-testid="sentinel-item"].is-fresh');
  await expect(fresh).toHaveCount(1);
  await expect(fresh).toContainText(EXTRA_EVENT_TITLE);
  await expect(fresh.locator(".sev__new")).toHaveText("新");
  // 新事件排在最前；页面没有被刷新过。
  await expect(items.first()).toContainText(EXTRA_EVENT_TITLE);
  expect(pageLoads).toBe(0);

  await logout(page);
});

test("「梯度图在前」：与全景图互换位置，刷新后还在，宽窄屏都放得下；再点一次换回来", async ({ page }, testInfo) => {
  await replayMarket(env, { prices: 1 });
  await openTerminal(page);
  const toggle = page.getByRole("button", { name: "梯度图在前" });
  const top = async (name: string): Promise<number> => (await card(page, name).boundingBox())?.y ?? Number.NaN;
  const ladderAbove = async (): Promise<boolean> => (await top("价格梯度图")) < (await top("主战区全景图"));
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  expect(await ladderAbove()).toBe(false);

  await toggle.click();
  await expect.poll(ladderAbove).toBe(true);
  await page.reload();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(card(page, "价格梯度图").locator("button.lchip").first()).toBeVisible();
  expect(await ladderAbove()).toBe(true);
  for (const width of [1440, 375]) {
    await page.setViewportSize({ width, height: 900 });
    await expectNoSideScroll(page);
    await page.screenshot({ path: testInfo.outputPath(`ladder-first-${width}.png`), fullPage: true, scale: "css" });
  }

  await toggle.click();
  await expect.poll(ladderAbove).toBe(false);
  await logout(page);
});

test("停在妖币页时不请求终端页的块，进了终端页才开始请求", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => {
    const match = /^\/api\/blocks\/([^/?]+)/.exec(new URL(request.url()).pathname);
    if (match?.[1] !== undefined) requested.push(match[1]);
  });
  const terminalRequests = (): string[] => requested.filter((name) => TERMINAL_BLOCKS.includes(name));

  await page.goto("/login");
  await page.getByLabel("订阅码").fill(code);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL(/\/squeeze$/);
  await expect(page.getByRole("heading", { name: "筛选总榜" })).toBeVisible();
  // 妖币页自己的块已经请求过：记录器在工作。
  await expect.poll(() => requested.length).toBeGreaterThan(0);

  // 这时推一轮终端块与实时价：事件流会广播「块更新了」，妖币页不该因此去拉终端块。
  await replayMarket(env, { prices: 1 });
  await page.waitForTimeout(NO_REQUEST_SETTLE_MS);
  expect(terminalRequests()).toEqual([]);

  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect(page).toHaveURL(/\/terminal$/);
  await expect.poll(() => new Set(terminalRequests()).size).toBe(TERMINAL_BLOCKS.length);

  await logout(page);
});

test("推过期的块后卡片标「数据延迟」「数据过期」，恢复推送后消失", async ({ page }) => {
  await replayMarket(env);
  await openTerminal(page);
  for (const name of AGED_CARDS) await expect(card(page, name)).not.toContainText("数据延迟");

  await replayMarket(env, { ageS: DELAYED_AGE_S });
  for (const name of AGED_CARDS) {
    await expect(card(page, name).getByRole("status").filter({ hasText: "数据延迟" })).toBeVisible({
      timeout: ALERT_TIMEOUT_MS,
    });
  }
  await expect(page.getByRole("region", { name: "关键指标" })).toContainText("行情概览数据延迟");
  // 期权块节奏 300 秒：同样的年龄还在正常范围内，不该被连带标记。
  await expect(card(page, "期权 · Deribit")).not.toContainText("数据延迟");

  await replayMarket(env, { ageS: STALE_AGE_S });
  for (const name of AGED_CARDS) {
    await expect(card(page, name).getByRole("status").filter({ hasText: "数据过期" })).toBeVisible({
      timeout: ALERT_TIMEOUT_MS,
    });
  }

  await replayMarket(env);
  for (const name of AGED_CARDS) {
    await expect(card(page, name)).not.toContainText("数据过期", { timeout: ALERT_TIMEOUT_MS });
    await expect(card(page, name)).not.toContainText("数据延迟");
  }

  await logout(page);
});
