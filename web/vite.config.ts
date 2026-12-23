import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

import { mockApiPlugin } from "./mock/mockApi.ts";

/** 本地中继地址；可用 VITE_RELAY_TARGET 覆盖。 */
const RELAY_TARGET = process.env["VITE_RELAY_TARGET"] ?? "http://127.0.0.1:8080";
const USE_MOCK = process.env["VITE_MOCK"] === "1";

export default defineConfig({
  plugins: [react(), ...(USE_MOCK ? [mockApiPlugin()] : [])],
  server: {
    port: 5173,
    strictPort: false,
    ...(USE_MOCK ? {} : { proxy: { "/api": { target: RELAY_TARGET, changeOrigin: false } } }),
  },
  build: {
    target: "es2022",
    sourcemap: false,
    // 第三方库（react / react-router / zod）单独成块：它们很少变，业务代码发版后浏览器缓存仍然有效。
    rolldownOptions: {
      output: { codeSplitting: { groups: [{ name: "vendor", test: /node_modules/ }] } },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
    unstubGlobals: true,
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/main.tsx", "src/vite-env.d.ts"],
      reporter: ["text-summary", "text", "json-summary"],
      thresholds: { lines: 80, statements: 80, functions: 80, branches: 70 },
    },
  },
});
