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

  it("历史回放期间不显示：那时本来就不提醒", () => {
    savePrefs({ sentinelSound: true });
    stubAudioContext();
    function Locked() {
      const api = usePrefs();
      return (
        <PrefsContext value={{ ...api, alertsLocked: "回放时不提醒" }}>
          <AlertStatus />
        </PrefsContext>
      );
    }
    setup(<Locked />);
    expect(screen.queryByRole("button", { name: /提醒/ })).toBeNull();
  });
});
