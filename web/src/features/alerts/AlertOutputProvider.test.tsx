import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PrefsProvider } from "../../app/PrefsProvider.tsx";
import { PrefsContext, usePrefs } from "../../app/prefsContext.ts";
import { ServicesContext } from "../../app/servicesContext.ts";
import { APP_CONFIG } from "../../config.ts";
import { PREFS_KEY } from "../../lib/prefs.ts";
import { stubAudioContext, stubNotification } from "../../test/browserAlerts.ts";
import { flushLocks, stubLocks } from "../../test/fakeLocks.ts";
import { fakeServices } from "../../test/render.tsx";
import { AlertOutputProvider } from "./AlertOutputProvider.tsx";
import { useAlertOutput } from "./alertOutputContext.ts";
import type { AlertOutputApi, AlertRequest } from "./alertOutputContext.ts";
import { AlertStatus } from "./AlertStatus.tsx";

const NOTE = { title: "到价", body: "BTC 突破 100,000", tag: "price:1" };
const BOTH: AlertRequest = { sound: true, notifications: [NOTE] };

function Grab({ onApi }: { readonly onApi: (api: AlertOutputApi) => void }) {
  const api = useAlertOutput();
  onApi(api);
  return (
    <>
      <button type="button" role="switch" aria-checked={api.sound.on} onClick={api.sound.toggle}>
        提示音
      </button>
      <button type="button" role="switch" aria-checked={api.notify.on} onClick={api.notify.toggle}>
        通知
      </button>
      <p data-testid="message">{api.message}</p>
      <p data-testid="blocked">{api.soundBlocked}</p>
    </>
  );
}

function savePrefs(prefs: Record<string, unknown>): void {
  window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "dark", scale: 2, ...prefs }));
}

/** 渲染提醒输出 + 顶栏状态；`latest()` 取最近一次渲染拿到的接口，`all` 是每次渲染拿到的。 */
function setup(children: React.ReactNode = <AlertStatus />) {
  const all: AlertOutputApi[] = [];
  const view = render(
    <ServicesContext value={fakeServices()}>
      <PrefsProvider>
        <AlertOutputProvider>
          <Grab onApi={(api) => all.push(api)} />
          {children}
        </AlertOutputProvider>
      </PrefsProvider>
    </ServicesContext>,
  );
  const latest = (): AlertOutputApi => all[all.length - 1]!;
  const emit = (request: AlertRequest) => {
    let result = { played: false, shown: 0 };
    act(() => {
      result = latest().emit(request);
    });
    return result;
  };
  return { ...view, all, latest, emit };
}

const storedPrefs = (): unknown => JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? "null");
const sound = () => screen.getByRole("switch", { name: "提示音" });
const notify = () => screen.getByRole("switch", { name: "通知" });

describe("提醒输出 · emit", () => {
  it("两个开关都关：什么也不做", () => {
    const audio = stubAudioContext();
    const api = stubNotification({ permission: "granted" });
    const { emit } = setup();
    expect(emit(BOTH)).toEqual({ played: false, shown: 0 });
    expect(audio.oscillators).toHaveLength(0);
    expect(api.shown).toHaveLength(0);
  });

  it("只按开着的开关提醒；emit 的引用始终不变，切换开关后立刻按新状态生效", async () => {
    const audio = stubAudioContext();
    const api = stubNotification({ permission: "granted" });
    const { emit, all } = setup();
    await userEvent.click(sound());
    expect(audio.oscillators).toHaveLength(2); // 打开时试听一声
    expect(emit(BOTH)).toEqual({ played: true, shown: 0 });
    await userEvent.click(notify());
    expect(emit({ sound: false, notifications: [NOTE] })).toEqual({ played: false, shown: 1 });
    expect(api.shown.at(-1)).toMatchObject(NOTE);
    expect(new Set(all.map((item) => item.emit)).size).toBe(1);
  });

  it("另一个标签页在响：这里不出声，通知照弹（同 tag 会互相顶掉）", async () => {
    const locks = stubLocks();
    locks.holdElsewhere(APP_CONFIG.alerts.soundLock);
    stubAudioContext();
    stubNotification({ permission: "granted" });
    const { emit } = setup();
    await userEvent.click(sound());
    await userEvent.click(notify());
    await act(flushLocks);
    expect(emit(BOTH)).toEqual({ played: false, shown: 1 });
  });

  it("浏览器把这个标签页冻结：先让位，免得占着位子谁都不响；解冻后重新排队", async () => {
    const locks = stubLocks();
    stubAudioContext();
    const { emit } = setup();
    await userEvent.click(sound());
    await act(flushLocks);
    expect(locks.isHeld(APP_CONFIG.alerts.soundLock)).toBe(true);
    document.dispatchEvent(new Event("freeze"));
    await act(flushLocks);
    expect(locks.isHeld(APP_CONFIG.alerts.soundLock)).toBe(false);
    document.dispatchEvent(new Event("resume"));
    await act(flushLocks);
    expect(emit(BOTH).played).toBe(true);
  });

  it("开关关着时解冻：不去排队", async () => {
    const locks = stubLocks();
    stubAudioContext();
    setup();
    document.dispatchEvent(new Event("freeze"));
    document.dispatchEvent(new Event("resume"));
    await act(flushLocks);
    expect(locks.isHeld(APP_CONFIG.alerts.soundLock)).toBe(false);
  });

  it("页面卸载后让出提示音的位子并关掉音频", async () => {
    const locks = stubLocks();
    const audio = stubAudioContext();
    const view = setup();
    await userEvent.click(sound());
    await act(flushLocks);
    expect(locks.isHeld(APP_CONFIG.alerts.soundLock)).toBe(true);
    view.unmount();
    await flushLocks();
    expect(locks.isHeld(APP_CONFIG.alerts.soundLock)).toBe(false);
    expect(audio.contexts[0]!.close).toHaveBeenCalled();
  });
});

describe("提醒输出 · 出不了声时说明", () => {
  it("上次打开的提示音，这次还没点过页面：写明「点一下页面后才能出声」，点过就消失", async () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext({ state: "suspended" });
    const { emit } = setup();
    expect(screen.getByTestId("blocked")).toHaveTextContent("点一下页面后才能出声");
    expect(emit(BOTH).played).toBe(false);
    await userEvent.click(document.body);
    expect(screen.getByTestId("blocked")).toBeEmptyDOMElement();
    expect(emit(BOTH).played).toBe(true);
  });

  it("点了也没恢复：说明一直在；开关关着时不显示", async () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext({ state: "suspended", resumable: false });
    setup();
    await userEvent.click(document.body);
    expect(screen.getByTestId("blocked")).toHaveTextContent("点一下页面后才能出声");
    await userEvent.click(sound());
    expect(screen.getByTestId("blocked")).toBeEmptyDOMElement();
  });

  it("系统中途打断（切到别的应用、来电）：重新说明，再点一下恢复", async () => {
    const audio = stubAudioContext();
    setup();
    await userEvent.click(sound());
    expect(screen.getByTestId("blocked")).toBeEmptyDOMElement();
    act(() => {
      audio.contexts[0]!.moveTo("interrupted");
    });
    expect(screen.getByTestId("blocked")).toHaveTextContent("点一下页面后才能出声");
    await userEvent.click(document.body);
    expect(screen.getByTestId("blocked")).toBeEmptyDOMElement();
  });

  it("这个页面里已经点过（例如刚点了登录）：不用再点一次", () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext();
    vi.stubGlobal("navigator", Object.create(navigator, { userActivation: { value: { hasBeenActive: true } } }));
    setup();
    expect(screen.getByTestId("blocked")).toBeEmptyDOMElement();
  });
});

describe("提醒输出 · 通知开关", () => {
  it("打开时弹一条样例；关掉不弹", async () => {
    const api = stubNotification({ permission: "default", answer: "granted" });
    setup();
    await userEvent.click(notify());
    expect(notify()).toHaveAttribute("aria-checked", "true");
    expect(api.shown).toHaveLength(1);
    expect(api.shown[0]!.title).toBe("通知已开启");
    await userEvent.click(notify());
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(api.shown).toHaveLength(1);
  });

  it("样例弹不出来（多数手机浏览器）：开关回落并说明", async () => {
    stubNotification({ permission: "granted", throwOnShow: true });
    setup();
    await userEvent.click(notify());
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toHaveTextContent("弹不出通知");
  });

  it("上次开着、这次真要弹时弹不出来：开关关掉并说明，不再装作开着", () => {
    savePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted", throwOnShow: true });
    const { emit } = setup();
    expect(notify()).toHaveAttribute("aria-checked", "true");
    expect(emit(BOTH)).toEqual({ played: false, shown: 0 });
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toHaveTextContent("弹不出通知");
  });
});

describe("提醒输出 · 权限中途被收回", () => {
  it("用户在浏览器设置里收回了权限：说的是没有权限，不说成浏览器不支持", () => {
    savePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    const { emit } = setup();
    api.setPermission("denied");
    expect(emit(BOTH)).toEqual({ played: false, shown: 0 });
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toHaveTextContent("浏览器没有授予通知权限");
    expect(screen.getByTestId("message")).not.toHaveTextContent("手机浏览器");
  });
});

describe("提醒输出 · 打开页面时就没有权限", () => {
  it("偏好开着、权限却是 default：开关关上、偏好也写成关，只说没有权限，不说「弹窗被关掉」", () => {
    savePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "default" });
    setup();
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(storedPrefs()).toMatchObject({ sentinelNotify: false });
    expect(screen.getByTestId("message")).toHaveTextContent("浏览器没有授予通知权限，开关已关闭");
    expect(screen.getByTestId("message")).not.toHaveTextContent("弹窗");
    expect(api.requestPermission).not.toHaveBeenCalled();
  });

  it("浏览器根本没有通知接口：不报错；真要弹时关上开关并说明", () => {
    savePrefs({ sentinelNotify: true });
    const { emit } = setup();
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(emit(BOTH)).toEqual({ played: false, shown: 0 });
    expect(storedPrefs()).toMatchObject({ sentinelNotify: false });
    expect(screen.getByTestId("message")).toHaveTextContent("不支持网页通知");
  });

  it("偏好本来就关着：没有权限也不说什么", () => {
    stubNotification({ permission: "denied" });
    setup();
    expect(screen.getByTestId("message")).toBeEmptyDOMElement();
  });
});

describe("提醒输出 · 别的标签页动了通知开关", () => {
  const changedElsewhere = (prefs: Record<string, unknown>): void => {
    savePrefs(prefs);
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: PREFS_KEY }));
    });
  };

  it("那边发现权限没了、关掉了开关：这里也说明；那边重新授权打开后，说明收掉", () => {
    savePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    setup();
    api.setPermission("denied");
    changedElsewhere({ sentinelNotify: false });
    expect(screen.getByTestId("message")).toHaveTextContent("浏览器没有授予通知权限");
    api.setPermission("granted");
    changedElsewhere({ sentinelNotify: true });
    expect(notify()).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("message")).toBeEmptyDOMElement();
  });

  it("那边刚授权打开、这里的权限晚一步才跟上：不把开关又关回去，权限到了照常弹", () => {
    savePrefs({ sentinelNotify: false });
    const api = stubNotification({ permission: "default" });
    const { emit } = setup();
    changedElsewhere({ sentinelNotify: true });
    expect(storedPrefs()).toMatchObject({ sentinelNotify: true });
    expect(screen.getByTestId("message")).toBeEmptyDOMElement();
    api.setPermission("granted");
    expect(emit(BOTH).shown).toBe(BOTH.notifications.length);
    expect(storedPrefs()).toMatchObject({ sentinelNotify: true });
  });

  it("权限还在、是用户在那边关的：这里跟着关，不说什么", () => {
    savePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    setup();
    changedElsewhere({ sentinelNotify: false });
    expect(notify()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toBeEmptyDOMElement();
  });
});

describe("顶栏 · 提醒状态", () => {
  it("都关着时不占地方；开着时显示「提醒开」，点一下全部静音，再点恢复原来开着的", async () => {
    stubAudioContext();
    stubNotification({ permission: "granted" });
    setup();
    expect(screen.queryByRole("button", { name: /提醒/ })).toBeNull();
    await userEvent.click(sound());
    await userEvent.click(screen.getByRole("button", { name: "提醒开" }));
    expect(sound()).toHaveAttribute("aria-checked", "false");
    await userEvent.click(screen.getByRole("button", { name: "提醒已关" }));
    expect(sound()).toHaveAttribute("aria-checked", "true");
    expect(notify()).toHaveAttribute("aria-checked", "false");
  });

  it("提示音出不了声时在旁边说明", () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext({ state: "suspended" });
    setup();
    expect(screen.getByRole("button", { name: "提醒开" }).parentElement).toHaveTextContent("点一下页面后才能出声");
  });

  it("静音后点恢复、权限已被拒：按钮旁边说明；点掉后消失", async () => {
    savePrefs({ sentinelNotify: true });
    const api = stubNotification({ permission: "granted" });
    setup();
    await userEvent.click(screen.getByRole("button", { name: "提醒开" }));
    api.setPermission("denied");
    await userEvent.click(screen.getByRole("button", { name: "提醒已关" }));
    const brief = screen.getByText("通知已关：没有权限");
    // 顶栏只放短句，全文在悬停提示里：终端页的哨兵卡另有全文，两处文字不能一样。
    expect(brief).toHaveAttribute("title", screen.getByTestId("message").textContent);
    expect(brief).not.toHaveTextContent("浏览器没有授予通知权限");
    expect(screen.getByRole("button", { name: "提醒已关" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "收起这句说明" }));
    expect(screen.queryByText("通知已关：没有权限")).toBeNull();
    expect(screen.getByTestId("message")).toBeEmptyDOMElement();
  });

  function Locked() {
    const api = usePrefs();
    return (
      <PrefsContext value={{ ...api, alertsLocked: "回放时不提醒" }}>
        <AlertStatus />
      </PrefsContext>
    );
  }

  it("历史回放期间不显示：那时本来就不提醒", () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext();
    setup(<Locked />);
    expect(screen.queryByRole("button", { name: /提醒/ })).toBeNull();
  });

  it("历史回放期间说明也不显示", () => {
    savePrefs({ sentinelNotify: true });
    stubNotification({ permission: "denied" });
    setup(<Locked />);
    expect(screen.getByTestId("message")).not.toBeEmptyDOMElement();
    expect(screen.queryByText(/^通知已关/)).toBeNull();
  });
});
