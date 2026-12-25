import { describe, expect, it, vi } from "vitest";

import { getRecentLogs } from "../../lib/logger.ts";
import { stubNotification } from "../../test/browserAlerts.ts";
import { stubServiceWorker } from "../../test/serviceWorker.ts";
import { NOTIFY_WORKER, createNotifyChannel } from "./notifyChannel.ts";

const NOTE = { title: "进入点火", body: "正文", tag: "squeeze:1" };

const logged = (event: string): boolean => getRecentLogs().some((entry) => entry.event === event);
const flush = async (): Promise<void> => {
  await new Promise((resolve) => setTimeout(resolve, 0));
};

describe("notifyChannel · 通知由谁来弹", () => {
  it("没有 service worker 的浏览器：页面自己弹，当场就知道成没成", () => {
    const { shown } = stubNotification({ permission: "granted" });
    const onFailed = vi.fn();
    expect(createNotifyChannel().show(NOTE, onFailed)).toBe(true);
    expect(shown.map((note) => note.title)).toEqual([NOTE.title]);
    expect(onFailed).not.toHaveBeenCalled();
  });

  it("没有权限：不注册、不弹，返回没弹出来", () => {
    stubNotification({ permission: "denied" });
    const worker = stubServiceWorker();
    expect(createNotifyChannel().show(NOTE, vi.fn())).toBe(false);
    expect(worker.register).not.toHaveBeenCalled();
  });

  it("有 service worker：交给它弹，标题、正文、tag 原样；页面自己不再弹一遍；只注册一次", async () => {
    const page = stubNotification({ permission: "granted" });
    const worker = stubServiceWorker();
    const channel = createNotifyChannel();
    expect(worker.register).not.toHaveBeenCalled();
    expect(channel.show(NOTE, vi.fn())).toBe(true);
    expect(channel.show({ ...NOTE, tag: "squeeze:2" }, vi.fn())).toBe(true);
    await flush();
    expect(worker.shown).toEqual([NOTE, { ...NOTE, tag: "squeeze:2" }]);
    expect(page.shown).toEqual([]);
    expect(worker.register).toHaveBeenCalledTimes(1);
    expect(worker.register).toHaveBeenCalledWith("/sw.js", NOTIFY_WORKER.options);
  });

  it("worker 还在装：先等它装好再弹，不丢", async () => {
    stubNotification({ permission: "granted" });
    const worker = stubServiceWorker({ installing: true });
    expect(createNotifyChannel().show(NOTE, vi.fn())).toBe(true);
    await flush();
    expect(worker.shown).toEqual([]);
    worker.activate();
    await flush();
    expect(worker.shown).toEqual([NOTE]);
  });

  it("等太久装不好：改由页面自己弹", async () => {
    vi.useFakeTimers();
    const page = stubNotification({ permission: "granted" });
    stubServiceWorker({ installing: true });
    createNotifyChannel().show(NOTE, vi.fn());
    await vi.advanceTimersByTimeAsync(NOTIFY_WORKER.readyTimeoutMs - 1);
    expect(page.shown).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1);
    expect(page.shown).toHaveLength(1);
    expect(logged("notify.worker_timeout")).toBe(true);
    vi.useRealTimers();
  });

  it.each([
    ["注册不上（隐私窗口）", { refuseRegister: true }, "notify.worker_failed"],
    ["注册上了但弹不出来", { refuseShow: true }, "notify.worker_show_failed"],
  ] as const)("%s：改由页面自己弹，并记日志", async (_name, options, event) => {
    const page = stubNotification({ permission: "granted" });
    stubServiceWorker(options);
    const onFailed = vi.fn();
    expect(createNotifyChannel().show(NOTE, onFailed)).toBe(true);
    await flush();
    expect(page.shown).toHaveLength(1);
    expect(onFailed).not.toHaveBeenCalled();
    expect(logged(event)).toBe(true);
  });

  it("两条路都弹不出来：过后告诉调用方，好关掉开关并说明", async () => {
    stubNotification({ permission: "granted", throwOnShow: true });
    stubServiceWorker({ refuseShow: true });
    const onFailed = vi.fn();
    expect(createNotifyChannel().show(NOTE, onFailed)).toBe(true);
    await flush();
    expect(onFailed).toHaveBeenCalledTimes(1);
  });

  it("上次没注册成，下次再试；提前准备好之后直接用", async () => {
    stubNotification({ permission: "granted" });
    const worker = stubServiceWorker();
    worker.register.mockRejectedValueOnce(new Error("offline"));
    const channel = createNotifyChannel();
    await channel.prepare();
    await channel.prepare();
    expect(worker.register).toHaveBeenCalledTimes(2);
    await channel.prepare();
    expect(worker.register).toHaveBeenCalledTimes(2);
  });

  it("不支持的浏览器里提前准备：安全地什么也不做", async () => {
    await expect(createNotifyChannel().prepare()).resolves.toBeUndefined();
  });
});
