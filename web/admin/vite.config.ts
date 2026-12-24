import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

/** 本地管理应用地址；可用 VITE_ADMIN_TARGET 覆盖。 */
const ADMIN_TARGET = process.env["VITE_ADMIN_TARGET"] ?? "http://127.0.0.1:8082";

/**
 * 管理后台的独立构建：入口、产物目录都与主站分开，公网静态目录里不会有它。
 * 在 web/ 下执行：vite --config admin/vite.config.ts（build / dev）、vitest run --config admin/vite.config.ts。
 */
export default defineConfig({
  root: import.meta.dirname,
  base: "/admin/",
  publicDir: "../public",
  cacheDir: "../node_modules/.vite/admin",
  plugins: [react()],
  server: {
    port: 5174,
    strictPort: false,
    // 共用 web/src 下的样式、组件与请求封装，它们在本入口的 root 之外。
    fs: { allow: [".."] },
    proxy: { "/admin/api": { target: ADMIN_TARGET, changeOrigin: false } },
  },
  build: {
    target: "es2022",
    sourcemap: false,
    outDir: "../dist-admin",
    // 产物目录在 root 之外，Vite 默认不敢清空，要显式打开。
    emptyOutDir: true,
  },
  test: {
    environment: "jsdom",
    // 默认 5 秒；整页用例在机器繁忙时会超过，与 setup.ts 里放宽的等待上限配套。
    testTimeout: 20_000,
    setupFiles: ["../src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    unstubGlobals: true,
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/main.tsx"],
      reportsDirectory: "../coverage/admin",
      reporter: ["text-summary", "text"],
      thresholds: { lines: 80, statements: 80, functions: 80, branches: 70 },
    },
  },
});
