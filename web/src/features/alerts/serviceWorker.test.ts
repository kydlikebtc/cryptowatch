import { readFileSync } from "node:fs";
import path from "node:path";
import { runInNewContext } from "node:vm";

import { describe, expect, it, vi } from "vitest";

import { NOTIFY_WORKER } from "./notifyChannel.ts";

const PUBLIC_DIR = path.resolve(import.meta.dirname, "../../../public");
const SOURCE = readFileSync(path.join(PUBLIC_DIR, "sw.js"), "utf8");
/** 只看代码：说明文字里会提到它不做哪些事。 */
const CODE = SOURCE.replaceAll(/\/\*[\s\S]*?\*\//g, "").replaceAll(/^\s*\/\/.*$/gm, "");

interface FakePage {
  readonly focused: boolean;
  readonly visibilityState: DocumentVisibilityState;
  readonly focus: ReturnType<typeof vi.fn<() => Promise<void>>>;
}

type Handler = (event: unknown) => void;

function fakePage(state: Partial<Pick<FakePage, "focused" | "visibilityState">> = {}, focusable = true): FakePage {
  return {
    focused: state.focused ?? false,
    visibilityState: state.visibilityState ?? "hidden",
    focus: vi.fn(() => (focusable ? Promise.resolve() : Promise.reject(new Error("InvalidAccessError")))),
  };
}

/** 在一个只有这几样东西的全局里跑脚本：它要是用了别的接口（fetch、caches…），当场就报错。 */
function runWorker(pages: readonly FakePage[] = []) {
  const handlers = new Map<string, Handler>();
  const matchAll = vi.fn(() => Promise.resolve(pages));
  const openWindow = vi.fn(() => Promise.resolve(null));
  const skipWaiting = vi.fn(() => Promise.resolve());
  const scope = {
    addEventListener: (type: string, handler: Handler) => {
      handlers.set(type, handler);
    },
    clients: { matchAll, openWindow },
    skipWaiting,
  };
  runInNewContext(SOURCE, { self: scope });
  const click = async () => {
    const notification = { close: vi.fn() };
    const waits: Promise<unknown>[] = [];
    handlers.get("notificationclick")?.({ notification, waitUntil: (work: Promise<unknown>) => waits.push(work) });
    await Promise.all(waits);
    return { notification, waits };
  };
  return { handlers, matchAll, openWindow, skipWaiting, click };
}

describe("sw.js · 只管通知", () => {
  it("不注册 fetch，也不碰缓存：页面与数据永远不会从它这里出来", () => {
    const { handlers } = runWorker();
    expect([...handlers.keys()].sort()).toEqual(["install", "notificationclick"]);
    expect(CODE).not.toMatch(/\bcaches\b|\bfetch\b|\brespondWith\b|\bCacheStorage\b|\bimportScripts\b|\bindexedDB\b/);
    expect(CODE).not.toMatch(/\bonfetch\b|\bnavigationPreload\b/);
  });

  it("新版本装好就用，不等所有标签页关掉", () => {
    const { handlers, skipWaiting } = runWorker();
    handlers.get("install")?.({});
    expect(skipWaiting).toHaveBeenCalledTimes(1);
  });

  it("点通知：收起它，回到正在看的那个页面，不另开窗口", async () => {
    const [hidden, visible, focused] = [fakePage(), fakePage({ visibilityState: "visible" }), fakePage({ focused: true })];
    const { click, matchAll, openWindow } = runWorker([hidden, visible, focused]);
    const { notification, waits } = await click();
    expect(notification.close).toHaveBeenCalledTimes(1);
    expect(waits).toHaveLength(1);
    expect(matchAll).toHaveBeenCalledWith({ type: "window", includeUncontrolled: true });
    expect([hidden, visible, focused].map((page) => page.focus.mock.calls.length)).toEqual([0, 0, 1]);
    expect(openWindow).not.toHaveBeenCalled();
  });

  it("没有正在看的：挑露着的；都藏着就挑第一个", async () => {
    const [hidden, visible] = [fakePage(), fakePage({ visibilityState: "visible" })];
    await runWorker([hidden, visible]).click();
    expect(visible.focus).toHaveBeenCalledTimes(1);
    const [first, second] = [fakePage(), fakePage()];
    await runWorker([first, second]).click();
    expect([first.focus.mock.calls.length, second.focus.mock.calls.length]).toEqual([1, 0]);
  });

  it("页面全关了、或浏览器不许切过去：新开首页", async () => {
    const closed = runWorker();
    await closed.click();
    expect(closed.openWindow).toHaveBeenCalledWith("/");
    const refused = runWorker([fakePage({}, false)]);
    await refused.click();
    expect(refused.openWindow).toHaveBeenCalledWith("/");
  });

  it("放在站点根目录：注册地址就是它，作用范围才盖得住每个页面", () => {
    expect(NOTIFY_WORKER.url).toBe("/sw.js");
    expect(NOTIFY_WORKER.options.updateViaCache).toBe("none");
  });
});

interface Manifest {
  readonly start_url: string;
  readonly display: string;
  readonly icons: readonly { readonly src: string; readonly sizes: string; readonly type: string }[];
}

/** PNG 文件头第 16 字节起是宽和高（各 4 字节，大端）。 */
function pngSize(file: string): string {
  const head = readFileSync(path.join(PUBLIC_DIR, file));
  expect(head.subarray(1, 4).toString("latin1")).toBe("PNG");
  return `${head.readUInt32BE(16)}x${head.readUInt32BE(20)}`;
}

describe("添加到主屏幕", () => {
  const manifest = JSON.parse(readFileSync(path.join(PUBLIC_DIR, "manifest.json"), "utf8")) as Manifest;
  const page = readFileSync(path.resolve(PUBLIC_DIR, "../index.html"), "utf8");

  it("清单：独立窗口打开首页；图标文件都在，尺寸与写的一致", () => {
    expect(manifest).toMatchObject({ start_url: "/", scope: "/", display: "standalone" });
    expect(manifest.icons.length).toBeGreaterThanOrEqual(2);
    for (const icon of manifest.icons) expect(pngSize(icon.src)).toBe(icon.sizes);
  });

  it("入口页指向清单与 iOS 图标（iOS 不认清单里的图标）", () => {
    expect(page).toContain('<link rel="manifest" href="/manifest.json" />');
    expect(page).toContain('<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png" />');
    expect(pngSize("/icons/apple-touch-icon.png")).toBe("180x180");
  });

  it("线上的内容安全策略写明放行同源的 worker 与清单", () => {
    const caddyfile = readFileSync(path.resolve(PUBLIC_DIR, "../../ops/Caddyfile"), "utf8");
    const policy = /\?Content-Security-Policy "([^"]+)"/.exec(caddyfile)?.[1] ?? "";
    const directives = policy.split(";").map((part) => part.trim());
    expect(directives).toContain("worker-src 'self'");
    expect(directives).toContain("manifest-src 'self'");
    expect(directives).toContain("script-src 'self'");
  });
});
