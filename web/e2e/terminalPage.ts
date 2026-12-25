import { expect } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

/** 终端页各用例共用的页面操作（不是用例文件）。 */

/** 按标题找卡片。 */
export function card(page: Page, name: string): Locator {
  return page.getByRole("region", { name, exact: true });
}

/**
 * 记下违反内容安全策略的地方，返回读取函数；要在打开页面之前调用。
 * 用浏览器派发的事件，不看控制台：控制台里的写法各家不同，有的会漏。
 * WebKit 画下拉框时用了它自己的行内样式，也报在页面头上，与我们的代码无关，不算。
 */
const TRACK_VIOLATIONS_SCRIPT = `
window.__violations = [];
document.addEventListener("securitypolicyviolation", (event) => {
  if (event.violatedDirective.startsWith("style-src") && event.target instanceof HTMLSelectElement) return;
  window.__violations.push(event.violatedDirective + " " + event.blockedURI);
});
`;

export async function trackViolations(page: Page): Promise<() => Promise<readonly string[]>> {
  await page.addInitScript({ content: TRACK_VIOLATIONS_SCRIPT });
  return () => page.evaluate<readonly string[]>("window.__violations");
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
