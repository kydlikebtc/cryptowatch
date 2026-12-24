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

/** 抽屉里的内容没有被撑宽：抽屉自己会裁掉溢出的部分，只看整页的滚动条看不出来。 */
export async function expectInside(content: Locator, width: number): Promise<void> {
  const box = await content.boundingBox();
  expect(box).not.toBeNull();
  expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(width);
  const overflow = await content.evaluate(
    (node: { readonly scrollWidth: number; readonly clientWidth: number }) => node.scrollWidth - node.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}
