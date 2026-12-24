import { describe, expect, it, vi } from "vitest";

import { getRecentLogs } from "../../lib/logger.ts";
import { stubAudioContext, stubNotification } from "../../test/browserAlerts.ts";
import { alertsEnabled, createBeeper, notifyPermission, requestNotifyPermission, showNotification } from "./browserAlerts.ts";

const PLAN = { title: "注意 · 破位", body: "一\n二", tag: "sentinel:abc" };
const BEEP = { freqsHz: [880, 1175], toneS: 0.12, gapS: 0.05, gain: 0.08 };

describe("浏览器通知", () => {
  it("浏览器不支持时：权限为 unsupported，请求与弹出都安全地什么也不做", async () => {
    expect(notifyPermission()).toBe("unsupported");
    await expect(requestNotifyPermission()).resolves.toBe("unsupported");
    expect(showNotification(PLAN)).toBe(false);
  });

  it("读取权限不会弹窗；请求权限才会，并返回用户的选择", async () => {
    const api = stubNotification({ permission: "default", answer: "granted" });
    expect(notifyPermission()).toBe("default");
    expect(api.requestPermission).not.toHaveBeenCalled();
    await expect(requestNotifyPermission()).resolves.toBe("granted");
    expect(api.requestPermission).toHaveBeenCalledTimes(1);
    expect(notifyPermission()).toBe("granted");
  });

  it("请求权限出错时退回当前权限并记日志", async () => {
    const api = stubNotification({ permission: "default" });
    api.requestPermission.mockRejectedValueOnce(new Error("boom"));
    await expect(requestNotifyPermission()).resolves.toBe("default");
    expect(getRecentLogs().some((entry) => entry.event === "notify.permission_failed")).toBe(true);
  });

  it("有权限时弹出：标题、正文、tag 原样传给浏览器；点通知回到页面", () => {
    const api = stubNotification({ permission: "granted" });
    const focus = vi.spyOn(window, "focus").mockImplementation(() => undefined);
    expect(showNotification(PLAN)).toBe(true);
    expect(api.shown).toHaveLength(1);
    expect(api.shown[0]).toMatchObject({ title: "注意 · 破位", body: "一\n二", tag: "sentinel:abc" });
    api.shown[0]!.onclick?.();
    expect(focus).toHaveBeenCalledTimes(1);
    expect(api.shown[0]!.close).toHaveBeenCalledTimes(1);
  });

  it("没有权限时不弹", () => {
    const api = stubNotification({ permission: "denied" });
    expect(showNotification(PLAN)).toBe(false);
    api.setPermission("default");
    expect(showNotification(PLAN)).toBe(false);
    expect(api.shown).toHaveLength(0);
  });

  it("构造通知抛错（手机浏览器）时兜住并记日志", () => {
    stubNotification({ permission: "granted", throwOnShow: true });
    expect(showNotification(PLAN)).toBe(false);
    expect(getRecentLogs().some((entry) => entry.event === "notify.show_failed")).toBe(true);
  });
});

describe("提示音", () => {
  it("浏览器不支持时什么也不做", () => {
    const beeper = createBeeper(BEEP);
    expect(beeper.unlock(true)).toBe(false);
    expect(beeper.play()).toBe(false);
    beeper.close();
  });

  it("到第一次 unlock 才创建音频上下文；之后复用同一个", () => {
    const audio = stubAudioContext();
    const beeper = createBeeper(BEEP);
    expect(audio.contexts).toHaveLength(0);
    expect(beeper.unlock(false)).toBe(true);
    beeper.unlock(false);
    beeper.play();
    expect(audio.contexts).toHaveLength(1);
  });

  it("响一声 = 按配置依次排两个音，音量走配置", () => {
    const audio = stubAudioContext();
    const beeper = createBeeper(BEEP);
    expect(beeper.play()).toBe(true);
    expect(audio.oscillators).toHaveLength(2);
    expect(audio.gains[0]!.gain.value).toBe(0.08);
    const [first, second] = audio.oscillators;
    expect(first!.frequency.setValueAtTime).toHaveBeenCalledWith(880, 10);
    expect(first!.start).toHaveBeenCalledWith(10);
    expect(first!.stop).toHaveBeenCalledWith(10.12);
    expect(second!.frequency.setValueAtTime).toHaveBeenCalledWith(1175, 10.17);
    expect(second!.start).toHaveBeenCalledWith(10.17);
    // 最后一个音结束后断开增益节点，不留垃圾。
    second!.onended?.();
    expect(audio.gains[0]!.disconnect).toHaveBeenCalledTimes(1);
  });

  it("被自动播放限制挡住时这一声放弃，不补响；手势解锁后恢复正常", () => {
    const audio = stubAudioContext({ state: "suspended" });
    const beeper = createBeeper(BEEP);
    // 这里的 resume 会成功，但 play 当下看到的还是 suspended：先放弃这一声。
    expect(beeper.play()).toBe(false);
    expect(audio.oscillators).toHaveLength(0);
    expect(audio.contexts[0]!.resume).toHaveBeenCalledTimes(1);
    expect(beeper.play()).toBe(true);
  });

  it("手势里 unlock(true) 会恢复上下文并试听一声", () => {
    const audio = stubAudioContext({ state: "suspended" });
    const beeper = createBeeper(BEEP);
    expect(beeper.unlock(true)).toBe(true);
    expect(audio.contexts[0]!.resume).toHaveBeenCalledTimes(1);
    expect(audio.oscillators).toHaveLength(2);
  });

  it("恢复失败、创建失败都兜住并记日志", async () => {
    const audio = stubAudioContext({ state: "suspended", resumable: false });
    const beeper = createBeeper(BEEP);
    expect(beeper.play()).toBe(false);
    await Promise.resolve();
    expect(getRecentLogs().some((entry) => entry.event === "beep.resume_failed")).toBe(true);
    expect(audio.contexts).toHaveLength(1);
    stubAudioContext({ throwOnCreate: true });
    expect(createBeeper(BEEP).unlock(true)).toBe(false);
    expect(getRecentLogs().some((entry) => entry.event === "beep.context_failed")).toBe(true);
  });

  it("close 关掉上下文；之后再用会重新创建", () => {
    const audio = stubAudioContext();
    const beeper = createBeeper(BEEP);
    beeper.play();
    beeper.close();
    expect(audio.contexts[0]!.close).toHaveBeenCalledTimes(1);
    beeper.close();
    expect(beeper.play()).toBe(true);
    expect(audio.contexts).toHaveLength(2);
  });

  it("状态：没点过页面是「锁着」，手势解锁后能响，中途被系统打断又回到锁着；关掉后重新开始", () => {
    const audio = stubAudioContext({ state: "suspended" });
    const beeper = createBeeper(BEEP);
    const seen: string[] = [];
    beeper.state.subscribe(() => seen.push(beeper.state.getState()));
    expect(beeper.state.getState()).toBe("locked");
    beeper.unlock(false);
    expect(beeper.state.getState()).toBe("ready");
    audio.contexts[0]!.moveTo("interrupted");
    expect(beeper.state.getState()).toBe("locked");
    beeper.unlock(false);
    expect(audio.contexts[0]!.resume).toHaveBeenCalledTimes(2);
    beeper.close();
    expect(seen).toEqual(["ready", "locked", "ready", "locked"]);
  });

  it("状态：浏览器没有音频接口、或创建不出来，都是「不支持」", () => {
    expect(createBeeper(BEEP).state.getState()).toBe("unsupported");
    stubAudioContext({ throwOnCreate: true });
    const beeper = createBeeper(BEEP);
    beeper.unlock(true);
    expect(beeper.state.getState()).toBe("unsupported");
  });
});

describe("alertsEnabled · 有没有真正开着的提醒", () => {
  it("提示音开着就算；通知还要看浏览器此刻的权限", () => {
    expect(alertsEnabled({ sentinelSound: false, sentinelNotify: false })).toBe(false);
    expect(alertsEnabled({ sentinelSound: true, sentinelNotify: false })).toBe(true);
    expect(alertsEnabled({ sentinelSound: false, sentinelNotify: true })).toBe(false);
    const api = stubNotification({ permission: "granted" });
    expect(alertsEnabled({ sentinelSound: false, sentinelNotify: true })).toBe(true);
    api.setPermission("denied");
    expect(alertsEnabled({ sentinelSound: false, sentinelNotify: true })).toBe(false);
  });
});
