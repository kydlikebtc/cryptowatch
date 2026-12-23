import { defineConfig, devices } from "@playwright/test";

import { e2ePorts } from "./e2e/ports.ts";

/**
 * 端到端测试：globalSetup 自行拉起本地栈（中继 + 夹具回放），见 e2e/stack.ts。
 * - 端口：E2E_PUBLIC_PORT / E2E_INGEST_PORT（默认 18080 / 18081，只监听回环地址）。
 * - 浏览器：默认用 Playwright 自带的 Chromium（先执行 `pnpm exec playwright install chromium`）；
 *   设 E2E_BROWSER_CHANNEL=chrome 可改用本机已安装的 Chrome。
 */
const channel = process.env["E2E_BROWSER_CHANNEL"];

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  outputDir: "./test-results",
  globalSetup: "./e2e/global-setup.ts",
  // 所有用例共用同一个订阅码（设备上限 3），必须按顺序单进程执行。
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: process.env["CI"] !== undefined,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  use: {
    baseURL: `http://127.0.0.1:${e2ePorts().publicPort}`,
    trace: "retain-on-failure",
    locale: "zh-CN",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], ...(channel ? { channel } : {}) },
    },
  ],
});
