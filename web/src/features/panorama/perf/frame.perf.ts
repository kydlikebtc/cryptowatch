import { appendFileSync, mkdirSync } from "node:fs";
import path from "node:path";

import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";

import { PANORAMA_CONFIG } from "../config.ts";
import type { HeatKind } from "../model/heat.ts";
import { PERF_BUDGET } from "./budget.ts";
import { readPerfEnv } from "./env.ts";
import { frameStats } from "./frameStats.ts";
import type { RepaintTrigger } from "./probe.ts";

/** 用真实的滚轮与指针输入连续操作最坏样例，量帧耗时与整图重绘耗时。 */

const { workDir } = readPerfEnv(process.env);
const HEATS: readonly HeatKind[] = ["net", "quad", "hl", "big"];
const TRIGGERS: readonly RepaintTrigger[] = ["theme", "scale", "block"];

function record(row: Readonly<Record<string, unknown>>): void {
  mkdirSync(workDir, { recursive: true });
  appendFileSync(path.join(workDir, "metrics.jsonl"), `${JSON.stringify({ at: new Date().toISOString(), ...row })}\n`);
}

const problems: string[] = [];

/** 打开测量页，选好热图层与 7 天视图（列数最多）。 */
async function open(page: Page, heat: HeatKind, theme: "dark" | "light" = "dark"): Promise<Locator> {
  // 只写要指定的两项，其余字段由页面按默认值补齐。这里不能引入 prefs.ts：它依赖 Vite 注入的环境变量。
  const prefs = JSON.stringify({ heat, viewId: "7d" });
  const site = JSON.stringify({ theme, scale: 2, sentinelSound: false, sentinelNotify: false });
  await page.addInitScript(
    ([key, value, siteKey, siteValue]) => {
      window.localStorage.setItem(key, value);
      window.localStorage.setItem(siteKey, siteValue);
    },
    [PANORAMA_CONFIG.storageKey, prefs, "cd.prefs.v1", site] as const,
  );
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("pageerror", (error) => problems.push(error.message));
  await page.goto("/");
  const stage = page.getByRole("application");
  await expect(stage).toBeVisible();
  await page.evaluate(() => document.fonts.ready.then(() => undefined));
  return stage;
}

/** 一轮：滚轮放大几下、来回拖动、滚轮缩小，直到时间用完。 */
async function zoomAndDrag(page: Page, stage: Locator, durationMs: number): Promise<number> {
  const box = await stage.boundingBox();
  if (box === null) throw new Error("画布不可见");
  const center = { x: box.x + box.width * 0.4, y: box.y + 220 };
  const deadline = Date.now() + durationMs;
  let inputs = 0;
  await page.mouse.move(center.x, center.y);
  for (let round = 0; Date.now() < deadline; round += 1) {
    const zoomIn = round % 2 === 0;
    for (let step = 0; step < 12 && Date.now() < deadline; step += 1, inputs += 1) {
      await page.mouse.wheel(0, zoomIn ? -60 : 60);
    }
    await page.mouse.down();
    for (let step = 0; step < 40 && Date.now() < deadline; step += 1, inputs += 1) {
      await page.mouse.move(center.x + Math.sin(step / 6) * 220, center.y + Math.cos(step / 9) * 40);
    }
    await page.mouse.up();
  }
  return inputs;
}

/** 两张画布的全部像素；用来证明计时结束时画面确实变了，而不是量了一个空动作。 */
function pixels(page: Page): Promise<string> {
  return page.evaluate(() => [...document.querySelectorAll("canvas")].map((canvas) => canvas.toDataURL()).join("|"));
}

test.beforeEach(() => {
  problems.length = 0;
});

test.afterEach(() => {
  // 生产 CSP 下的内联样式、脚本违规都会以 console error 的形式出现。
  expect(problems).toEqual([]);
});

for (const heat of HEATS) {
  test(`连续缩放与拖动：${heat} 层`, async ({ page }) => {
    const stage = await open(page, heat);
    const before = await pixels(page);
    await page.evaluate(() => window.__panorama?.startFrames());
    const inputs = await zoomAndDrag(page, stage, PERF_BUDGET.durationMs);
    const samples = await page.evaluate(() => window.__panorama?.stopFrames() ?? null);
    if (samples === null) throw new Error("页面上没有探针");
    const { durations, longFrames } = samples;
    const stats = frameStats(durations, PERF_BUDGET.frameP95Ms);
    const slow = durations.flatMap((ms, index) => (ms > PERF_BUDGET.frameP95Ms ? [{ index, ms }] : []));
    record({ kind: "frames", heat, inputs, ...stats, slow, longFrames });
    expect((await pixels(page)) === before, "操作后视野应当变化").toBe(false);
    expect(inputs).toBeGreaterThan(200);
    expect(stats.p95).toBeLessThanOrEqual(PERF_BUDGET.frameP95Ms);
  });
}

for (const heat of HEATS) {
  test(`整图重绘：${heat} 层`, async ({ page }) => {
    await open(page, heat);
    for (const trigger of TRIGGERS) {
      const samples: number[] = [];
      if (trigger !== "block") {
        const before = await pixels(page);
        const [, after] = await page.evaluate(async (name) => {
          const ms = await window.__panorama?.repaint(name);
          const canvases = [...document.querySelectorAll("canvas")];
          return [ms, canvases.map((canvas) => canvas.toDataURL()).join("|")] as const;
        }, trigger);
        expect(after === before, `${trigger} 触发后画布应当变化`).toBe(false);
      }
      for (let round = 0; round < PERF_BUDGET.repaintRounds; round += 1) {
        samples.push(await page.evaluate((name) => window.__panorama?.repaint(name) ?? Number.NaN, trigger));
      }
      const stats = frameStats(samples, PERF_BUDGET.repaintMs);
      record({ kind: "repaint", heat, trigger, ...stats });
      expect(stats.max, `${trigger} 触发的整图重绘`).toBeLessThanOrEqual(PERF_BUDGET.repaintMs);
    }
  });
}

if (process.env["PANO_PERF_SHOTS"] === "1") {
  for (const theme of ["dark", "light"] as const) {
    for (const width of [1440, 390]) {
      for (const heat of HEATS) {
        test(`截图：${theme} ${width} ${heat}`, async ({ page }) => {
          await page.setViewportSize({ width, height: 1000 });
          const stage = await open(page, heat, theme);
          await stage.hover({ position: { x: Math.min(width, 900) * 0.4, y: 200 } });
          await page.screenshot({ path: path.join(workDir, "shots", `${theme}-${width}-${heat}.png`), fullPage: true });
        });
      }
    }
  }
}
