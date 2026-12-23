import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

import { readPerfEnv } from "./env.ts";

/**
 * 全景图帧耗时测量。在 web/ 下执行：
 *   E2E_BROWSER_CHANNEL=chrome ./node_modules/.bin/playwright test -c src/features/panorama/perf/playwright.perf.config.ts
 * 会自行构建并在 127.0.0.1 上起预览服务，测完自动停掉。环境变量见 env.ts；
 * 另设 PANO_PERF_SHOTS=1 时顺带把深浅主题、宽窄屏的截图存到结果目录。
 */
const WEB_DIR = path.resolve(import.meta.dirname, "../../../..");
const { port, workDir, channel } = readPerfEnv(process.env);
const vite = "./node_modules/.bin/vite";
const viteConfig = path.relative(WEB_DIR, path.join(import.meta.dirname, "vite.perf.config.ts"));

export default defineConfig({
  testDir: import.meta.dirname,
  testMatch: "**/*.perf.ts",
  outputDir: path.join(workDir, "results"),
  // 帧耗时只有在没有别的用例抢 CPU 时才有意义。
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  reporter: [["list"]],
  use: { baseURL: `http://127.0.0.1:${port}`, locale: "zh-CN" },
  projects: [
    {
      name: "desktop",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1440, height: 1000 },
        deviceScaleFactor: 2,
        ...(channel === undefined ? {} : { channel }),
      },
    },
  ],
  webServer: {
    command: `${vite} build -c ${viteConfig} && ${vite} preview -c ${viteConfig}`,
    cwd: WEB_DIR,
    url: `http://127.0.0.1:${port}/`,
    reuseExistingServer: false,
    timeout: 120_000,
    gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
  },
});
