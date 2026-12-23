import { randomBytes } from "node:crypto";
import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

/**
 * 管理后台的端到端测试，自己拉起后台（e2e/admin_stack.py），与主站的用例互不影响。
 * - 先构建：pnpm exec vite build --config admin/vite.config.ts；再在 web/ 下执行
 *   pnpm exec playwright test --config admin/playwright.config.ts。
 * - 端口：E2E_ADMIN_PORT / E2E_PUBLIC_PORT（默认 20082 / 20080，只监听回环地址）。
 * - 浏览器：设 E2E_BROWSER_CHANNEL=chrome 可改用本机已安装的 Chrome。
 */
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const PYTHON = process.env["E2E_PYTHON"] ?? path.join(REPO_ROOT, ".venv", "bin", "python");
const channel = process.env["E2E_BROWSER_CHANNEL"];

// 写回环境变量：测试进程继承同一份，用例才拿得到口令与端口。
process.env["E2E_ADMIN_PORT"] ??= "20082";
process.env["E2E_PUBLIC_PORT"] ??= "20080";
process.env["E2E_ADMIN_TOKEN"] ??= randomBytes(24).toString("hex");
process.env["E2E_ADMIN_STATIC"] ??= path.join(REPO_ROOT, "web", "dist-admin");

const ORIGIN = `http://127.0.0.1:${process.env["E2E_ADMIN_PORT"]}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  outputDir: "../test-results/admin",
  // 登录有限速，且用例共用一个后台：按顺序单进程执行。
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: process.env["CI"] !== undefined,
  timeout: 60_000,
  reporter: [["list"]],
  webServer: {
    command: `"${PYTHON}" "${path.join(import.meta.dirname, "e2e", "admin_stack.py")}"`,
    url: `${ORIGIN}/admin/`,
    reuseExistingServer: false,
    gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
    timeout: 30_000,
  },
  use: { baseURL: ORIGIN, trace: "off", locale: "zh-CN" },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"], ...(channel ? { channel } : {}) } },
  ],
});
