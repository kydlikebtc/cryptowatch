import { readFileSync } from "node:fs";
import path from "node:path";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

import { readPerfEnv } from "./env.ts";

/** 性能测量页的构建与预览：生产模式构建，预览时带上生产的 CSP，产物放临时目录。 */
const CADDYFILE = path.resolve(import.meta.dirname, "../../../../../ops/Caddyfile");

function productionCsp(): string {
  const match = /\?Content-Security-Policy "([^"]+)"/.exec(readFileSync(CADDYFILE, "utf8"));
  if (!match?.[1]) throw new Error(`在 ${CADDYFILE} 里找不到 Content-Security-Policy`);
  return match[1];
}

const { port, workDir } = readPerfEnv(process.env);

export default defineConfig({
  root: import.meta.dirname,
  publicDir: false,
  plugins: [react()],
  build: { target: "es2022", outDir: path.join(workDir, "dist"), emptyOutDir: true },
  preview: { host: "127.0.0.1", port, strictPort: true, headers: { "Content-Security-Policy": productionCsp() } },
});
