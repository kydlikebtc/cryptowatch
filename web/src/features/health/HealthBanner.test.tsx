import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ApiError } from "../../data/http.ts";
import { TERMINAL_BLOCK_NAMES } from "../../contract/index.ts";
import { blockFixture, coreFixture, squeezeFixture } from "../../test/fixtures.ts";
import { fakeServices, renderWithApp } from "../../test/render.tsx";
import { HealthBanner } from "./HealthBanner.tsx";

const T0 = 1_797_674_400_000;
const core = coreFixture();
const healthyCore = {
  ...core,
  payload: { notices: [], data_health: core.payload.data_health.filter((s) => s.ok) },
};

async function renderBanner(options: Parameters<typeof fakeServices>[0]) {
  const services = fakeServices(options);
  renderWithApp(<HealthBanner />, { services, route: "/squeeze" });
  await waitFor(() => {
    expect(services.blockStore.getState().core.status).not.toBe("idle");
    expect(services.blockStore.getState().core.refreshing).toBe(false);
  });
}

describe("HealthBanner · 妖币页", () => {
  it("一切正常时不渲染任何告警", async () => {
    await renderBanner({ core: healthyCore, nowMs: T0 + 60_000 });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/数据延迟|数据过期|数据源异常/)).not.toBeInTheDocument();
  });

  it("超过 1.5 倍 cadence：数据延迟", async () => {
    await renderBanner({ core: healthyCore, nowMs: T0 + 901_000 });
    expect(await screen.findByText("妖币雷达 · 数据延迟")).toBeInTheDocument();
    expect(screen.queryByText(/数据过期/)).not.toBeInTheDocument();
  });

  it("刚好 1.5 倍 cadence 不算延迟", async () => {
    await renderBanner({ core: healthyCore, nowMs: T0 + 900_000 });
    expect(screen.queryByText(/数据延迟/)).not.toBeInTheDocument();
  });

  it("超过 3 倍 cadence：数据过期，用 alert 角色播报", async () => {
    await renderBanner({ core: healthyCore, nowMs: T0 + 1_801_000 });
    expect(await screen.findByText("妖币雷达 · 数据过期")).toBeInTheDocument();
    expect(screen.getAllByRole("alert").length).toBeGreaterThan(0);
  });

  it("有 ok=false 的数据源时显示告警条与公告", async () => {
    await renderBanner({ nowMs: T0 + 60_000 });
    expect(await screen.findByText("数据源异常（1/3）")).toBeInTheDocument();
    expect(screen.getByText(/okx\.rubik：HTTP 429/)).toBeInTheDocument();
    expect(screen.getByText(/OKX 多空比数据暂时延迟/)).toBeInTheDocument();
  });

  it("刷新失败但仍有旧数据时提示正在重试", async () => {
    const services = fakeServices({ core: healthyCore, nowMs: T0 + 60_000 });
    renderWithApp(<HealthBanner />, { services, route: "/squeeze" });
    // 必须等首次拉取完成：否则这次刷新会与首次请求合并，或在没有旧数据时失败。
    await waitFor(() => {
      expect(services.blockStore.getState().squeeze.status).toBe("ready");
      expect(services.blockStore.getState().squeeze.refreshing).toBe(false);
    });
    services.replies.squeeze = new Error("boom");
    await services.blockStore.refresh("squeeze");
    expect(await screen.findByText("妖币雷达 · 刷新失败")).toBeInTheDocument();
  });

  it("系统状态块读取失败时要明确提示（它没有自己的页面可以报错）", async () => {
    await renderBanner({ core: new ApiError(500, "internal"), nowMs: T0 + 60_000 });
    expect(await screen.findByText("系统状态 · 刷新失败")).toBeInTheDocument();
    expect(screen.getByText(/500 internal/)).toBeInTheDocument();
  });

  it("妖币雷达首次加载失败时不在告警条重复（页面自己会显示错误）", async () => {
    const services = fakeServices({ core: healthyCore, squeeze: new ApiError(500, "internal") });
    renderWithApp(<HealthBanner />, { services, route: "/squeeze" });
    await waitFor(() => {
      expect(services.blockStore.getState().squeeze.status).toBe("error");
    });
    expect(screen.queryByText(/刷新失败/)).not.toBeInTheDocument();
  });

  it("妖币数据在、系统状态块还没有数据：明确说无法确认数据源健康", async () => {
    await renderBanner({ core: null, nowMs: T0 + 60_000 });
    expect(await screen.findByText("系统状态暂不可用")).toBeInTheDocument();
    expect(screen.getByText(/无法确认数据源健康/)).toBeInTheDocument();
  });

  it("两个块都没有数据时不重复提示（页面自己会显示暂无数据）", async () => {
    await renderBanner({ core: null, squeeze: null, nowMs: T0 + 60_000 });
    expect(screen.queryByText("系统状态暂不可用")).not.toBeInTheDocument();
  });

  it("squeeze 夹具本身通过校验（防止测试数据失效）", () => {
    expect(squeezeFixture().cadence_s).toBe(600);
  });
});

describe("HealthBanner · 按页面汇总", () => {
  const market = blockFixture("market");
  const healthyMarket = {
    ...market,
    payload: { ...market.payload, data_health: market.payload.data_health.filter((source) => source.ok) },
  };

  async function renderAt(route: string, options: Parameters<typeof fakeServices>[0] = {}) {
    const services = fakeServices(options);
    renderWithApp(<HealthBanner />, { services, route });
    await waitFor(() => {
      const states = services.blockStore.getState();
      for (const name of services.syncScope.getState()) {
        expect(states[name].status).not.toBe("idle");
        expect(states[name].refreshing).toBe(false);
      }
    });
    return services;
  }

  it("终端页：不拉取也不汇总妖币页的块，妖币页的数据源告警与公告不出现", async () => {
    const services = await renderAt("/terminal", { market: healthyMarket, nowMs: T0 + 30_000 });
    expect(services.syncScope.getState()).toEqual(TERMINAL_BLOCK_NAMES);
    expect(services.blockStore.getState().squeeze.status).toBe("idle");
    expect(services.blockStore.getState().core.status).toBe("idle");
    expect(screen.getByTestId("health-banner")).toBeEmptyDOMElement();
    expect(screen.queryByText(/okx\.rubik|公告/)).not.toBeInTheDocument();
  });

  it("妖币页：不拉取终端页的块", async () => {
    const services = await renderAt("/squeeze", { core: healthyCore, nowMs: T0 + 60_000 });
    expect(services.syncScope.getState()).toEqual(["squeeze", "core"]);
    for (const name of TERMINAL_BLOCK_NAMES) expect(services.blockStore.getState()[name].status).toBe("idle");
  });

  it("终端页：延迟与过期各汇总成一条，过期用 alert 角色", async () => {
    await renderAt("/terminal", { market: healthyMarket, nowMs: T0 + 200_000 });
    const stale = await screen.findByText("BTC 终端 · 数据过期");
    expect(stale.closest("[role=alert]")).toHaveTextContent("行情概览（3 分钟前）");
    expect(stale.closest("[role=alert]")).toHaveTextContent("哨兵");
    // 期权块 300 秒节奏，此时还新鲜。
    expect(screen.getByTestId("health-banner")).not.toHaveTextContent("期权");
    expect(screen.queryByText("BTC 终端 · 数据延迟")).not.toBeInTheDocument();
  });

  it("终端页：行情数据源异常、部分块暂无数据、读取失败都会汇总", async () => {
    const services = await renderAt("/terminal", {
      range: null,
      pivots: new ApiError(500, "internal"),
      nowMs: T0 + 30_000,
    });
    const banner = screen.getByTestId("health-banner");
    expect(await screen.findByText(`行情数据源异常（1/${market.payload.data_health.length}）`)).toBeInTheDocument();
    expect(banner).toHaveTextContent("bybit.ws：连接中断");
    expect(banner).toHaveTextContent("BTC 终端 · 部分数据暂缺");
    expect(banner).toHaveTextContent("动态箱体与波段还没有数据");
    expect(banner).toHaveTextContent("BTC 终端 · 读取失败");
    expect(banner).toHaveTextContent("拐点：服务器返回错误（500 internal）");
    expect(services.blockStore.getState().squeeze.status).toBe("idle");
  });

  it("不在任何数据页面上时不显示告警", async () => {
    const services = await renderAt("/somewhere-else");
    expect(services.syncScope.getState()).toEqual([]);
    expect(screen.getByTestId("health-banner")).toBeEmptyDOMElement();
  });
});
