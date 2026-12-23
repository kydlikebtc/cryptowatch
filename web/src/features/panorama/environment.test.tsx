import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createThemeSource, useDevicePixelRatio, useHostWidth } from "./environment.ts";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("主题来源", () => {
  it("属性没变返回同一个快照；换主题后重新读并通知", async () => {
    const root = document.createElement("div");
    document.body.append(root);
    root.style.fontSize = "16px";
    root.style.setProperty("--up", "#0a0");
    const source = createThemeSource(root);
    const first = source.getSnapshot();
    expect(first.scale).toBeCloseTo(16 / 13, 9);
    expect(first.palette.up).toBe("#0a0");
    expect(source.getSnapshot()).toBe(first);

    const listener = vi.fn();
    const stop = source.subscribe(listener);
    root.dataset["theme"] = "light";
    await vi.waitFor(() => {
      expect(listener).toHaveBeenCalledTimes(1);
    });
    expect(source.getSnapshot()).not.toBe(first);
    stop();
    root.dataset["theme"] = "dark";
    await Promise.resolve();
    expect(listener).toHaveBeenCalledTimes(1);
    root.remove();
  });
});

describe("设备像素比", () => {
  it("有上限；窗口变化或换屏后更新，并按新分辨率重新登记", () => {
    const queries: { media: string; fire: () => void }[] = [];
    vi.stubGlobal("matchMedia", (media: string) => {
      const listeners = new Set<() => void>();
      const query = {
        addEventListener: (_: string, listener: () => void) => listeners.add(listener),
        removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
      };
      queries.push({ media, fire: () => { for (const listener of [...listeners]) listener(); } });
      return query;
    });
    vi.stubGlobal("devicePixelRatio", 2);
    const { result, unmount } = renderHook(() => useDevicePixelRatio());
    expect(result.current).toBe(2);
    vi.stubGlobal("devicePixelRatio", 8);
    act(() => { queries.at(-1)!.fire(); });
    expect(result.current).toBe(3);
    expect(queries.at(-1)!.media).toBe("(resolution: 8dppx)");
    vi.stubGlobal("devicePixelRatio", 1);
    act(() => { window.dispatchEvent(new Event("resize")); });
    expect(result.current).toBe(1);
    unmount();
  });
});

describe("容器宽度", () => {
  function Host() {
    const { width, attach } = useHostWidth();
    return <div ref={attach} data-testid="host">{width}</div>;
  }

  it("量不到宽度时用兜底值；尺寸变化后更新，卸载时停止观察", () => {
    let notify = (): void => undefined;
    const disconnect = vi.fn();
    vi.stubGlobal("ResizeObserver", class {
      constructor(callback: () => void) { notify = callback; }
      observe = vi.fn();
      disconnect = disconnect;
    });
    const { unmount } = render(<Host />);
    const host = screen.getByTestId("host");
    expect(host).toHaveTextContent("960");
    vi.spyOn(host, "clientWidth", "get").mockReturnValue(733.9);
    act(() => { notify(); });
    expect(host).toHaveTextContent("733");
    unmount();
    expect(disconnect).toHaveBeenCalled();
  });
});
