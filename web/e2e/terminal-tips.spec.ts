import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { expectNoSideScroll } from "./p4Page.ts";
import { replayMarket, stackFromEnv } from "./stack.ts";
import { logout, openTerminal } from "./terminalPage.ts";

/** 指标名与表头上的说明：触屏点一下、键盘按回车 / 空格都看得到，收得起来；窄屏下不出屏幕、不撑出横向滚动。 */
const { code, env } = stackFromEnv();

const NARROW_VIEWPORT = { width: 375, height: 812 };

/** 等两帧：聚焦会把页面滚过去，滚动会收起说明，要等那次滚动的事件过去了再打开。 */
const NEXT_FRAMES = "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))";

const tip = (page: Page): Locator => page.getByRole("tooltip");
const triggers = (page: Page): Locator => page.locator("main .tip");
const ma55 = (page: Page): Locator => page.getByRole("region", { name: "关键指标" }).getByRole("button", { name: /^MA55/ });

test.beforeEach(async () => {
  await replayMarket(env, { prices: 1 });
});

test("键盘：聚焦后回车或空格打开，再按一次或按 Esc 收起，移开焦点也收起", async ({ page }) => {
  await openTerminal(page, code);
  const trigger = ma55(page);
  await trigger.focus();
  await page.evaluate(NEXT_FRAMES);
  await expect(tip(page)).toHaveCount(0);
  for (const [open, close] of [["Enter", "Enter"], ["Space", "Escape"]] as const) {
    await page.keyboard.press(open);
    await expect(tip(page)).toBeInViewport({ ratio: 1 });
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press(close);
    await expect(tip(page)).toHaveCount(0);
    await expect(trigger).toBeFocused();
  }
  await page.keyboard.press("Enter");
  await expect(tip(page)).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(tip(page)).toHaveCount(0);
  await logout(page);
});

test.describe("触屏", () => {
  test.use({ hasTouch: true, viewport: NARROW_VIEWPORT });

  test("点一下看说明，再点一下、或点别处收起", async ({ page }, testInfo) => {
    await openTerminal(page, code);
    await ma55(page).tap();
    await expect(tip(page)).toBeInViewport({ ratio: 1 });
    await expectNoSideScroll(page);
    await page.screenshot({ path: testInfo.outputPath("tip-375.png") });
    await ma55(page).tap();
    await expect(tip(page)).toHaveCount(0);
    await ma55(page).tap();
    await expect(tip(page)).toBeVisible();
    await page.getByRole("heading", { name: "BTC 终端" }).tap();
    await expect(tip(page)).toHaveCount(0);
    await logout(page);
  });

  test("终端页上的每一处说明都打得开，都在屏幕以内，不撑出横向滚动", async ({ page }) => {
    await openTerminal(page, code);
    await expect(ma55(page)).toBeVisible();
    await expectNoSideScroll(page);
    const count = await triggers(page).count();
    expect(count).toBeGreaterThan(20);
    for (let index = 0; index < count; index += 1) {
      const trigger = triggers(page).nth(index);
      await trigger.focus();
      await page.evaluate(NEXT_FRAMES);
      await page.keyboard.press("Enter");
      await expect(tip(page)).toBeVisible();
      const box = await tip(page).boundingBox();
      const where = (await trigger.textContent()) ?? String(index);
      expect(box, where).not.toBeNull();
      expect(box?.x ?? -1, where).toBeGreaterThanOrEqual(0);
      expect((box?.x ?? 0) + (box?.width ?? 0), where).toBeLessThanOrEqual(NARROW_VIEWPORT.width);
      await expectNoSideScroll(page);
      await page.keyboard.press("Escape");
      await expect(tip(page)).toHaveCount(0);
    }
    await logout(page);
  });
});
