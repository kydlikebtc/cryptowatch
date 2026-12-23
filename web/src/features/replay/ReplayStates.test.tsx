import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SchemaVersionError } from "../../contract/index.ts";
import { ApiError, UnauthorizedError } from "../../data/http.ts";
import { fakeServices } from "../../test/render.tsx";
import { INDEX, MIN, banner, renderReplay as setup, snapshotOf, text } from "../../test/replay.tsx";
import type { Loose } from "../../test/replay.tsx";

/** 回放横幅在各种不完整的情况下怎么说：未登录、内容偏早、缺快照、读不到。 */

afterEach(() => {
  vi.useRealTimers();
});

describe("带码链接打开历史时刻", () => {
  it("登录完成之后才读可回看的范围：登录前的 401 不会让滑块一直停用", async () => {
    const services = fakeServices({ authed: false });
    let loggedIn = false;
    const login = services.auth.login;
    services.auth.login = (code) => {
      loggedIn = true;
      return login(code);
    };
    setup({
      services,
      initialCode: "DEMO-0000",
      index: () => (loggedIn ? Promise.resolve(INDEX) : Promise.reject(new UnauthorizedError())),
    });
    const bar = within(await banner());
    await waitFor(() => {
      expect(bar.getByRole("slider", { name: "回放时刻" })).toBeEnabled();
    });
    expect(bar.queryByText(/读不到可回看的范围/)).toBeNull();
  });
});

describe("内容比正在看的时刻早", () => {
  /** 抽稀之后：内容是 5 分钟前的，但当时一直在正常更新。 */
  const thinned: Loose = async (name, at) => {
    const result = await snapshotOf(name, at);
    if (result.status !== "ok" || name !== "market") return result;
    const generatedMs = at - 5 * MIN;
    const envelope = { ...result.envelope, generated_ms: generatedMs };
    return { status: "ok", envelope, snapshot: { generatedMs, lastSeenMs: at - 30_000 } };
  };

  it("横幅说明是哪些块、最早是什么时候、为什么；不当成数据过期", async () => {
    setup({ snapshot: thinned });
    const bar = await banner();
    await waitFor(() => {
      expect(bar).toHaveTextContent("行情概览的内容生成于更早的时刻（最早 2026-12-18 14:30）");
    });
    expect(bar).toHaveTextContent("7 天以前的快照每 5 分钟只留一份");
    expect(screen.queryByText(/数据过期|数据延迟/)).toBeNull();
  });

  it("都是一个周期之内的，就不出这句话", async () => {
    setup();
    const bar = await banner();
    await waitFor(() => {
      expect(text("status")).toBe("ready");
    });
    expect(bar).not.toHaveTextContent("生成于更早的时刻");
  });
});

describe("缺快照与失败", () => {
  it("个别块没有快照 / 版本不兼容：横幅说明是哪些，其余照常显示，整页不报错", async () => {
    setup({
      snapshot: (name, at) => {
        if (name === "macro") return Promise.resolve({ status: "no_snapshot" });
        if (name === "options") return Promise.reject(new SchemaVersionError("options", "options-9.0", [1]));
        return snapshotOf(name, at);
      },
    });
    const bar = await banner();
    await waitFor(() => {
      expect(bar).toHaveTextContent("该时刻没有快照：宏观");
    });
    expect(bar).toHaveTextContent("无法显示：期权");
    expect(text("status")).toBe("ready");
    expect(screen.getAllByText(/该时刻的快照版本不兼容/).length).toBeGreaterThan(0);
    expect(within(bar).queryByText("读取中…")).toBeNull();
  });

  it("读取期间横幅标明正在读取", async () => {
    setup({ snapshot: () => new Promise(() => undefined) });
    expect(within(await banner()).getByText("读取中…")).toBeInTheDocument();
  });

  it("快照明细：列出每个块的生成时刻与最后确认的时刻", async () => {
    setup({
      snapshot: async (name, at) => {
        const result = await snapshotOf(name, at);
        if (result.status !== "ok") return result;
        return { ...result, snapshot: { generatedMs: at - 90 * MIN, lastSeenMs: at - MIN } };
      },
    });
    const bar = await banner();
    await userEvent.click(within(bar).getByText("快照明细"));
    expect(within(bar).getByRole("columnheader", { name: "最后确认" })).toBeInTheDocument();
    const row = await within(bar).findByRole("row", { name: /行情概览/ });
    expect(row).toHaveTextContent("12-18 13:05");
    expect(row).toHaveTextContent("12-18 14:34");
  });

  it("读不到可回看范围：说明原因，滑块停用，前后移动仍可用；暂时性的会自己重试", async () => {
    let failures = 1;
    const { fetchIndexFn } = setup({
      index: () => {
        failures -= 1;
        return failures >= 0 ? Promise.reject(new ApiError(503, "archive_unavailable")) : Promise.resolve(INDEX);
      },
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const bar = within(await banner());
    expect(await bar.findByText(/快照归档暂时不可用/)).toBeInTheDocument();
    expect(bar.getByRole("slider", { name: "回放时刻" })).toBeDisabled();
    expect(bar.getByRole("button", { name: "前一格" })).toBeEnabled();
    await act(() => vi.advanceTimersByTimeAsync(6_000));
    await waitFor(() => {
      expect(bar.getByRole("slider", { name: "回放时刻" })).toBeEnabled();
    });
    expect(fetchIndexFn).toHaveBeenCalledTimes(2);
    expect(bar.queryByText(/快照归档暂时不可用/)).toBeNull();
  });

  it("归档还是空的：明说没有可回看的内容", async () => {
    setup({ index: () => Promise.resolve({ firstMs: null, lastMs: null, blocks: [] }) });
    expect(await within(await banner()).findByText("归档里还没有快照")).toBeInTheDocument();
  });
});
