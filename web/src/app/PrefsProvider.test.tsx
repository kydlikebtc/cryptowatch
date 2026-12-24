import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PREFS_KEY } from "../lib/prefs.ts";
import type { PrefsStorage } from "../lib/prefs.ts";
import { fakeServices } from "../test/render.tsx";
import { PrefsProvider } from "./PrefsProvider.tsx";
import { usePrefs } from "./prefsContext.ts";
import { ServicesContext } from "./servicesContext.ts";

const BASE = { theme: "dark", scale: 2, sentinelSound: false, sentinelNotify: false };

function View() {
  const { prefs, stepScale, setTheme, setSentinelAlert } = usePrefs();
  return (
    <>
      <output>{JSON.stringify(prefs)}</output>
      <button
        type="button"
        onClick={() => {
          stepScale(1);
        }}
      >
        放大
      </button>
      <button
        type="button"
        onClick={() => {
          setTheme("light");
          setSentinelAlert("sentinelNotify", true);
        }}
      >
        连改两项
      </button>
    </>
  );
}

function setup(storage: PrefsStorage = window.localStorage) {
  return render(
    <ServicesContext value={{ ...fakeServices(), storage }}>
      <PrefsProvider>
        <View />
      </PrefsProvider>
    </ServicesContext>,
  );
}

const shown = (): unknown => JSON.parse(screen.getByRole("status").textContent);
const stored = (): unknown => JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? "null");
const put = (prefs: unknown): void => {
  window.localStorage.setItem(PREFS_KEY, typeof prefs === "string" ? prefs : JSON.stringify(prefs));
};

/** 另一个标签页改了存储：浏览器只在「别的」标签页里派发 storage 事件。 */
function changedElsewhere(prefs: unknown): void {
  put(prefs);
  act(() => {
    window.dispatchEvent(new StorageEvent("storage", { key: PREFS_KEY }));
  });
}

describe("PrefsProvider · 几个标签页共用一份偏好", () => {
  it("另一个标签页改了偏好：这里跟着变，主题也跟着换", () => {
    put(BASE);
    setup();
    changedElsewhere({ ...BASE, theme: "light", sentinelSound: true });
    expect(shown()).toEqual({ ...BASE, theme: "light", sentinelSound: true });
    expect(document.documentElement.dataset["theme"]).toBe("light");
  });

  it("只改自己那一项：别的标签页刚关掉的提示音不会被旧值重新打开", async () => {
    put({ ...BASE, sentinelSound: true });
    setup();
    put(BASE); // 另一个标签页关掉了提示音，这里还没收到事件
    await userEvent.click(screen.getByRole("button", { name: "放大" }));
    expect(stored()).toEqual({ ...BASE, scale: 3 });
    expect(shown()).toEqual({ ...BASE, scale: 3 });
  });

  it("一次点击里连改两项都留得住", async () => {
    setup();
    await userEvent.click(screen.getByRole("button", { name: "连改两项" }));
    expect(stored()).toEqual({ ...BASE, theme: "light", sentinelNotify: true });
    expect(shown()).toEqual(stored());
  });

  it("别的键变了不理会；存储被整个清空时回到默认值", () => {
    put({ ...BASE, scale: 4 });
    setup();
    put({ ...BASE, scale: 1 });
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: "other" }));
    });
    expect(shown()).toMatchObject({ scale: 4 });
    window.localStorage.clear();
    act(() => {
      window.dispatchEvent(new StorageEvent("storage", { key: null }));
    });
    expect(shown()).toEqual(BASE);
  });

  it("别处写进来看不懂的内容：保持现在的偏好", () => {
    put({ ...BASE, scale: 4 });
    setup();
    changedElsewhere("{坏了");
    expect(shown()).toMatchObject({ scale: 4 });
  });

  it("存不进去（无痕模式、空间满）：本页内照常生效，接着改也不会退回旧值", async () => {
    const storage: PrefsStorage = {
      getItem: () => JSON.stringify(BASE),
      setItem: vi.fn(() => {
        throw new DOMException("full", "QuotaExceededError");
      }),
    };
    setup(storage);
    await userEvent.click(screen.getByRole("button", { name: "放大" }));
    await userEvent.click(screen.getByRole("button", { name: "放大" }));
    expect(shown()).toMatchObject({ scale: 4 });
  });
});
