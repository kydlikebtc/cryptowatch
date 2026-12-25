import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, onTestFinished } from "vitest";

import { PrefsProvider } from "../../app/PrefsProvider.tsx";
import { ServicesContext } from "../../app/servicesContext.ts";
import { stubNotification } from "../../test/browserAlerts.ts";
import { storePrefs } from "../../test/liveSync.ts";
import { fakeServices } from "../../test/render.tsx";
import { stubServiceWorker } from "../../test/serviceWorker.ts";
import { AlertOutputProvider } from "./AlertOutputProvider.tsx";
import { useAlertOutput } from "./alertOutputContext.ts";
import { AlertSwitches } from "./AlertSwitches.tsx";

const NOTE = { title: "到价", body: "BTC 突破 100,000", tag: "price:1" };

function Probe() {
  const { emit, message } = useAlertOutput();
  return (
    <>
      <AlertSwitches label="提醒" soundTitle="" notifyTitle="" />
      <button type="button" onClick={() => emit({ sound: false, notifications: [NOTE] })}>
        发一条
      </button>
      <p data-testid="message">{message}</p>
    </>
  );
}

function setup() {
  render(
    <ServicesContext value={fakeServices()}>
      <PrefsProvider>
        <AlertOutputProvider>
          <Probe />
        </AlertOutputProvider>
      </PrefsProvider>
    </ServicesContext>,
  );
}

const toggle = () => screen.getByRole("switch", { name: "浏览器通知" });
const settle = async (): Promise<void> => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

describe("提醒输出 · 由 service worker 弹通知", () => {
  it("开关没开过：不注册，浏览器里不多出任何东西", async () => {
    stubNotification({ permission: "granted" });
    const worker = stubServiceWorker();
    setup();
    await settle();
    expect(worker.register).not.toHaveBeenCalled();
  });

  it("手机浏览器（页面自己弹会抛错）：打开开关先弹样例，之后的提醒照样弹得出来", async () => {
    stubNotification({ permission: "default", answer: "granted", throwOnShow: true });
    const worker = stubServiceWorker();
    setup();
    await userEvent.click(toggle());
    await settle();
    expect(toggle()).toHaveAttribute("aria-checked", "true");
    await userEvent.click(screen.getByRole("button", { name: "发一条" }));
    await settle();
    expect(worker.shown.map((note) => note.title)).toEqual(["通知已开启", "到价"]);
    expect(toggle()).toHaveAttribute("aria-checked", "true");
  });

  it("上次就开着：打开页面就先把 worker 装好", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted" });
    const worker = stubServiceWorker();
    setup();
    await settle();
    expect(worker.register).toHaveBeenCalledTimes(1);
    expect(worker.shown).toEqual([]);
  });

  it("过后才发现两条路都弹不出来：关掉开关并说明，不装作还开着", async () => {
    storePrefs({ sentinelNotify: true });
    stubNotification({ permission: "granted", throwOnShow: true });
    stubServiceWorker({ refuseShow: true });
    setup();
    await userEvent.click(screen.getByRole("button", { name: "发一条" }));
    await settle();
    expect(toggle()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toHaveTextContent("这个浏览器弹不出通知");
  });

  it("iOS 上还在浏览器里打开（没有通知接口）：告诉用户先添加到主屏幕", async () => {
    Object.defineProperty(navigator, "standalone", { configurable: true, value: false });
    onTestFinished(() => {
      Reflect.deleteProperty(navigator, "standalone");
    });
    setup();
    await userEvent.click(toggle());
    await settle();
    expect(toggle()).toHaveAttribute("aria-checked", "false");
    expect(screen.getByTestId("message")).toHaveTextContent("添加到主屏幕");
  });
});
