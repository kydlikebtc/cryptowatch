import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../data/http.ts";
import { PREFS_KEY } from "../../lib/prefs.ts";
import { FIXTURE_NOW_MS, fakeServices } from "../../test/render.tsx";
import { AT, INDEX, MIN, banner, go, priceAt, renderReplay as setup, text } from "../../test/replay.tsx";
import { ReplayEntry } from "./ReplayEntry.tsx";
import { useReplay } from "./replayContext.ts";

afterEach(() => {
  vi.useRealTimers();
});

describe("进入回放", () => {
  it("带 ?at= 打开：固定横幅、当时的内容、当时的价格；不启动实时同步", async () => {
    const { services, now } = setup();
    const bar = await banner();
    expect(bar).toHaveTextContent(
      "回放中 · 2026-12-18 14:35（北京时间）· 这是当时页面显示的内容，不是按当前规则重算的结果",
    );
    await waitFor(() => {
      expect(text("price")).toBe(String(priceAt(AT)));
    });
    expect(text("status")).toBe("ready");
    expect(text("freshness")).toBe("none"); // 页面据此显示「快照价」
    expect(now.ms).toBe(AT);
    expect(services.startSync).not.toHaveBeenCalled();
    expect(services.priceFeed.retain).not.toHaveBeenCalled();
    expect(services.blockStore.getState().market.status).toBe("idle");
  });

  it("从实时进入：停掉实时同步，换成回放数据源；提示音与通知按关闭处理，用户的偏好不动", async () => {
    const stored = JSON.stringify({ theme: "dark", scale: 2, sentinelSound: true, sentinelNotify: true });
    window.localStorage.setItem(PREFS_KEY, stored);
    const { services } = setup({ route: "/terminal" });
    await waitFor(() => {
      expect(text("status")).toBe("ready");
    });
    expect(screen.queryByRole("region", { name: "历史回放" })).toBeNull();
    expect(services.startSync).toHaveBeenCalledTimes(1);
    expect(text("alerts")).toBe("true/true");
    const stop = vi.mocked(services.startSync).mock.results[0]!.value as ReturnType<typeof vi.fn>;

    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    await banner();
    expect(text("url")).toBe(`/terminal?at=${FIXTURE_NOW_MS - (FIXTURE_NOW_MS % MIN)}`);
    expect(stop).toHaveBeenCalledTimes(1);
    expect(services.startSync).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "回放" })).toBeNull();
    expect(text("alerts")).toBe("false/false");
    expect(window.localStorage.getItem(PREFS_KEY)).toBe(stored);
  });

  it("地址里的时刻不合法或还没到：前者照常实时，后者回到此刻", async () => {
    setup({ route: `/terminal?at=${FIXTURE_NOW_MS + 86_400_000}` });
    await banner();
    await waitFor(() => {
      expect(text("url")).toBe(`/terminal?at=${FIXTURE_NOW_MS}`);
    });
  });

  it("不在数据页面上（登录页）时忽略 at", async () => {
    const services = fakeServices({ authed: false });
    setup({ route: `/login?at=${AT}`, services });
    expect(await screen.findByRole("heading", { name: "订阅登录" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "历史回放" })).toBeNull();
  });
});

describe("移动时刻", () => {
  it("前一格 / 后一格按步长走，换步长后按新的走，且不往浏览历史里堆", async () => {
    const { calls } = setup();
    const bar = within(await banner());
    await userEvent.click(bar.getByRole("button", { name: "前一格" }));
    await waitFor(() => {
      expect(text("price")).toBe(String(priceAt(AT - 5 * MIN)));
    });
    expect(text("url")).toBe(`/terminal?at=${AT - 5 * MIN}`);
    await userEvent.selectOptions(bar.getByRole("combobox", { name: "步长" }), "1 分钟");
    await userEvent.click(bar.getByRole("button", { name: "后一格" }));
    await waitFor(() => {
      expect(text("price")).toBe(String(priceAt(AT - 4 * MIN)));
    });
    expect(calls("market")).toEqual([AT, AT - 5 * MIN, AT - 4 * MIN]);
  });

  it("拖动滑块：停下来才读取，只读最后停的那个时刻", async () => {
    const { calls } = setup();
    const bar = within(await banner());
    const slider = bar.getByRole("slider", { name: "回放时刻" });
    await waitFor(() => {
      expect(slider).toBeEnabled();
    });
    await waitFor(() => {
      expect(text("status")).toBe("ready");
    });
    vi.useFakeTimers();
    for (const step of [1, 2, 3]) {
      fireEvent.change(slider, { target: { value: String(AT + step * 60 * MIN) } });
      await act(() => vi.advanceTimersByTimeAsync(100));
    }
    // 拖动途中先显示要去的时刻，还没发请求。
    expect(bar.getByTestId("replay-target")).toHaveTextContent("2026-12-18 17:35");
    expect(calls("market")).toEqual([AT]);
    await act(() => vi.advanceTimersByTimeAsync(400));
    expect(calls("market")).toEqual([AT, AT + 180 * MIN]);
    expect(text("price")).toBe(String(priceAt(AT + 180 * MIN)));
    expect(slider).toHaveValue(String(AT + 180 * MIN));
  });

  it("连点按钮：停下来才读取，只读最后停的那个时刻；每点一下都接着往前走", async () => {
    const { calls } = setup();
    const bar = within(await banner());
    await waitFor(() => {
      expect(text("status")).toBe("ready");
    });
    vi.useFakeTimers();
    for (let i = 0; i < 6; i += 1) {
      fireEvent.click(bar.getByRole("button", { name: "前一格" }));
      await act(() => vi.advanceTimersByTimeAsync(100));
    }
    expect(bar.getByTestId("replay-target")).toHaveTextContent("2026-12-18 14:05");
    expect(calls("market")).toEqual([AT]);
    await act(() => vi.advanceTimersByTimeAsync(400));
    expect(calls("market")).toEqual([AT, AT - 30 * MIN]);
    expect(bar.queryByTestId("replay-target")).toBeNull();
  });

  it("页面开久了会重读可回看的范围：最早的时刻一直在往后推", async () => {
    let shift = 0;
    const { fetchIndexFn } = setup({
      index: () => Promise.resolve({ ...INDEX, firstMs: AT - 20 * MIN + shift }),
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const bar = within(await banner());
    const slider = bar.getByRole("slider", { name: "回放时刻" });
    await waitFor(() => {
      expect(slider).toHaveAttribute("min", String(AT - 20 * MIN));
    });
    shift = 10 * MIN;
    await act(() => vi.advanceTimersByTimeAsync(5 * MIN + 1000));
    expect(slider).toHaveAttribute("min", String(AT - 10 * MIN));
    expect(fetchIndexFn).toHaveBeenCalledTimes(2);
  });

  it("重读范围失败时沿用已知的范围，不把滑块弄没", async () => {
    let calls = 0;
    setup({
      index: () => {
        calls += 1;
        return calls === 1 ? Promise.resolve(INDEX) : Promise.reject(new ApiError(503, "archive_unavailable"));
      },
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const bar = within(await banner());
    const slider = bar.getByRole("slider", { name: "回放时刻" });
    await waitFor(() => {
      expect(slider).toBeEnabled();
    });
    await act(() => vi.advanceTimersByTimeAsync(5 * MIN + 1000));
    expect(calls).toBeGreaterThan(1);
    expect(slider).toBeEnabled();
    expect(bar.queryByText(/读不到可回看的范围/)).toBeNull();
  });

  it("到了范围的尽头，对应的按钮停用", async () => {
    setup({ index: () => Promise.resolve({ ...INDEX, firstMs: AT }) });
    const bar = within(await banner());
    await waitFor(() => {
      expect(bar.getByRole("button", { name: "前一格" })).toBeDisabled();
    });
    expect(bar.getByRole("button", { name: "后一格" })).toBeEnabled();
  });
});

describe("退出回放", () => {
  it("回到实时：去掉 at，恢复实时同步，且旧内容先按对账中处理", async () => {
    const { services } = setup({ route: "/terminal" });
    await waitFor(() => {
      expect(text("status")).toBe("ready");
    });
    const livePrice = text("price");
    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    const bar = within(await banner());
    const refresh = vi.spyOn(services.blockStore, "refresh");
    await userEvent.click(bar.getByRole("button", { name: "回到实时" }));
    await waitFor(() => {
      expect(screen.queryByRole("region", { name: "历史回放" })).toBeNull();
    });
    expect(text("url")).toBe("/terminal");
    expect(text("price")).toBe(livePrice);
    expect(services.startSync).toHaveBeenCalledTimes(2);
    // 离开期间的数据变化不该被当成「刚发生」：先标成对账中，再由同步接手。
    expect(refresh.mock.calls[0]).toEqual(["market", { resume: true }]);
  });

  it("浏览器后退也能退出", async () => {
    setup({ route: "/terminal" });
    await userEvent.click(await screen.findByRole("button", { name: "回放" }));
    await banner();
    await act(async () => {
      await go(-1);
    });
    await waitFor(() => {
      expect(screen.queryByRole("region", { name: "历史回放" })).toBeNull();
    });
  });
});

describe("没有接上回放时", () => {
  it("入口按钮不出现，页面照常", () => {
    function Peek() {
      return <span>{useReplay() === null ? "没有回放" : "有回放"}</span>;
    }
    render(
      <>
        <ReplayEntry />
        <Peek />
      </>,
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("没有回放")).toBeInTheDocument();
  });
});
