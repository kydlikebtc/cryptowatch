import { expect } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

/** 终端页各用例共用的页面操作（不是用例文件）。 */

/** 按标题找卡片。 */
export function card(page: Page, name: string): Locator {
  return page.getByRole("region", { name, exact: true });
}

/** 用订阅码登录并进到终端页。 */
export async function openTerminal(page: Page, code: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("订阅码").fill(code);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).toHaveURL(/\/squeeze$/);
  await page.getByRole("link", { name: "BTC 终端" }).click();
  await expect(page).toHaveURL(/\/terminal$/);
  await expect(page.getByRole("heading", { name: "BTC 终端" })).toBeVisible();
}

export async function logout(page: Page): Promise<void> {
  await page.getByRole("button", { name: "退出", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
}
