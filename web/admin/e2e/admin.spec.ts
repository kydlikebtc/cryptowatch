import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";

const TOKEN = process.env["E2E_ADMIN_TOKEN"] ?? "";
const PUBLIC = `http://127.0.0.1:${process.env["E2E_PUBLIC_PORT"] ?? ""}`;
const HTTP_NO_CONTENT = 204;
const HTTP_UNAUTHORIZED = 401;
const PHONE = { width: 390, height: 844 } as const;
/** 窄于这个宽度，一行只排得下几个字，一格就能占满整屏。 */
const MIN_TEXT_PX = 200;

/** 收集脚本异常与 CSP 拦截；登录前的 401 是正常的，不算。 */
function watchProblems(page: Page): readonly string[] {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("401")) problems.push(message.text());
  });
  return problems;
}

async function signIn(page: Page, path = "/admin/"): Promise<void> {
  await page.goto(path);
  await page.getByLabel("管理口令").fill(TOKEN);
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("navigation")).toBeVisible();
}

function userLogin(request: APIRequestContext, code: string) {
  return request.post(`${PUBLIC}/api/auth/login`, { headers: { Origin: PUBLIC }, data: { code } });
}

test("发码、明文只出现一次、用户能登录、吊销后被踢下线", async ({ page, playwright }) => {
  const problems = watchProblems(page);
  await signIn(page);
  await page.getByLabel("标签").fill("端到端");
  await page.getByRole("button", { name: "生成订阅码" }).click();
  const plaintext = (await page.locator(".issued__code").innerText()).trim();
  expect(plaintext).toMatch(/^E2E-/);

  const user = await playwright.request.newContext();
  expect((await userLogin(user, plaintext)).status()).toBe(HTTP_NO_CONTENT);
  expect((await user.get(`${PUBLIC}/api/me`)).ok()).toBe(true);

  await page.getByRole("button", { name: "已保存，清除" }).click();
  await page.getByRole("button", { name: "确认清除" }).click();
  await expect(page.getByText(plaintext)).toHaveCount(0);
  await page.reload();
  const row = page.getByRole("row", { name: /端到端/ }).first();
  await expect(row).toContainText("1/3");
  expect(await page.content()).not.toContain(plaintext);

  await row.getByRole("link", { name: /的会话/ }).click();
  await expect(page.getByRole("region", { name: "会话" }).getByText("在线")).toBeVisible();
  await page.getByRole("link", { name: "订阅码" }).click();
  await row.getByRole("button", { name: /^吊销/ }).click();
  await row.getByRole("button", { name: /^确认吊销/ }).click();
  await expect(page.getByText(/已吊销 #\d+，踢下线 1 个会话/)).toBeVisible();
  await expect(row).toContainText("已吊销");
  expect((await user.get(`${PUBLIC}/api/me`)).status()).toBe(HTTP_UNAUTHORIZED);
  expect((await userLogin(user, plaintext)).status()).toBe(HTTP_UNAUTHORIZED);

  const audit = page.getByRole("region", { name: "管理操作审计" });
  await expect(audit.getByRole("row", { name: /吊销/ })).toContainText("成功");
  await expect(audit.getByRole("row", { name: /发码/ })).toContainText("成功");
  await user.dispose();
  expect(problems).toEqual([]);
});

test("数据健康与规则版本能读到真实块；深链接登录后留在原页面；退出后接口不可用", async ({ page }) => {
  const problems = watchProblems(page);
  await signIn(page, "/admin/health");
  const blocks = page.getByRole("region", { name: "数据块" });
  await expect(blocks.getByRole("row", { name: /^score/ })).toContainText("score-");
  await expect(page.getByRole("region", { name: "快照归档" })).toContainText("还没有数据");
  const ops = page.getByRole("region", { name: "运维告警" });
  await expect(ops).toContainText("没有进行中的告警");
  await expect(ops.getByRole("alert")).toHaveCount(0); // 后台线程真的在跑
  await page.getByRole("link", { name: "规则版本" }).click();
  await expect(page.getByRole("region", { name: "评分版本" })).toContainText("线上版本");
  await expect(page.getByRole("region", { name: "当前版本" }).getByRole("row", { name: /^squeeze/ }).first()).toBeVisible();

  await page.getByRole("button", { name: "退出" }).click();
  await expect(page.getByText("已退出登录。")).toBeVisible();
  expect((await page.request.get("/admin/api/codes")).status()).toBe(HTTP_UNAUTHORIZED);
  expect(problems).toEqual([]);
});

test("手机宽度：长文本列不被挤成竖条，表格自己横向滚动，整页不横滚", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await signIn(page);
  // 前面的用例发过码：发码记录一定带细节（登录记录的细节是空的，不能拿来量）。
  const audit = page.getByRole("region", { name: "管理操作审计" });
  const detail = audit.getByRole("row", { name: /发码/ }).first().locator(".cell--wrap");
  await expect(detail).toBeVisible();
  const width = await detail.evaluate((cell) => cell.getBoundingClientRect().width);
  expect(width).toBeGreaterThanOrEqual(MIN_TEXT_PX);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBe(0);
});

test("公开端口上没有任何管理路由", async ({ page }) => {
  for (const path of ["/admin", "/admin/", "/admin/api/codes", "/admin/api/login"]) {
    const response = await page.request.get(`${PUBLIC}${path}`);
    expect(response.status(), path).toBe(404);
  }
});
