import { expect } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

/** P4 用例共用的页面操作（不是用例文件）。 */

/** KPI 条里的评分卡。 */
export function scoreCard(page: Page): Locator {
  return page.getByRole("region", { name: "关键指标" }).getByRole("group", { name: "综合评分", exact: true });
}

/** 整页没有横向滚动条。 */
export async function expectNoSideScroll(page: Page): Promise<void> {
  const root = "document.documentElement";
  expect(await page.evaluate<number>(`${root}.scrollWidth - ${root}.clientWidth`)).toBeLessThanOrEqual(0);
}
