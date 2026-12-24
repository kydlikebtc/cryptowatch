import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { UnauthorizedError, apiFetch } from "../data/http.ts";
import { PREFS_KEY } from "../lib/prefs.ts";
import { jsonResponse, queuedFetch } from "../test/http.ts";
import { fakeServices, renderWithApp } from "../test/render.tsx";
import { AppRoutes } from "./AppRoutes.tsx";

/** 等妖币页数据就绪（加载态与就绪态各有一个同名标题，直接等标题会拿到被替换掉的节点）。 */
async function expectSqueezeReady(): Promise<void> {
  await screen.findByRole("region", { name: "筛选总榜" });
  expect(screen.getByRole("heading", { name: "妖币雷达" })).toBeInTheDocument();
}

describe("路由与登录流程", () => {
  it("未登录访问任何页面都会到登录页", async () => {
    renderWithApp(<AppRoutes />, { route: "/squeeze", services: fakeServices({ authed: false }) });
    expect(await screen.findByLabelText("订阅码")).toBeInTheDocument();
    expect(screen.getByText("仅供研究，不构成投资建议")).toBeInTheDocument();
  });

  it("输入订阅码登录后进入妖币页", async () => {
    const user = userEvent.setup();
    const services = fakeServices({ authed: false });
    renderWithApp(<AppRoutes />, { route: "/login", services });
    await user.type(await screen.findByLabelText("订阅码"), "demo-aaaa-bbbb");
    await user.click(screen.getByRole("button", { name: "登录" }));
    await expectSqueezeReady();
    expect(services.auth.login).toHaveBeenCalledWith("demo-aaaa-bbbb");
    expect(services.startSync).toHaveBeenCalledTimes(1);
  });

  it("订阅码错误时给出提示并留在登录页", async () => {
    const user = userEvent.setup();
    renderWithApp(<AppRoutes />, { route: "/login", services: fakeServices({ authed: false }) });
    await user.type(await screen.findByLabelText("订阅码"), "wrong");
    await user.click(screen.getByRole("button", { name: "登录" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("订阅码无效");
    expect(screen.getByLabelText("订阅码")).toBeInTheDocument();
  });

  it("空订阅码不能提交", async () => {
    const services = fakeServices({ authed: false });
    renderWithApp(<AppRoutes />, { route: "/login", services });
    await screen.findByLabelText("订阅码");
    expect(screen.getByRole("button", { name: "登录" })).toBeDisabled();
  });

  it("带码链接：自动登录并进入妖币页", async () => {
    const services = fakeServices({ authed: false });
    let finishLogin: () => void = () => undefined;
    const login = vi.fn(
      () =>
        new Promise<{ ok: true }>((resolve) => {
          finishLogin = () => {
            services.setAuthed(true);
            resolve({ ok: true });
          };
        }),
    );
    services.auth.login = login;
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "DEMO-AAAA-BBBB" });
    expect(await screen.findByText("正在使用链接中的订阅码登录…")).toBeInTheDocument();
    expect(screen.queryByLabelText("订阅码")).not.toBeInTheDocument();
    finishLogin();
    await expectSqueezeReady();
    expect(login).toHaveBeenCalledTimes(1);
    expect(login).toHaveBeenCalledWith("DEMO-AAAA-BBBB");
  });

  it("已登录时打开带码链接：不自动换号，先问是否切换", async () => {
    const services = fakeServices({ authed: true });
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "DEMO-OTHER" });
    await expectSqueezeReady();
    const prompt = await screen.findByRole("region", { name: "切换订阅" });
    expect(prompt).toHaveTextContent("当前已登录为「演示订阅」");
    expect(services.auth.login).not.toHaveBeenCalled();
    expect(services.auth.logout).not.toHaveBeenCalled();
  });

  it("已登录时打开带码链接：选择保持当前登录后提示消失，会话不变", async () => {
    const user = userEvent.setup();
    const services = fakeServices({ authed: true });
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "DEMO-OTHER" });
    const prompt = await screen.findByRole("region", { name: "切换订阅" });
    await user.click(within(prompt).getByRole("button", { name: "保持当前登录" }));
    expect(screen.queryByRole("region", { name: "切换订阅" })).not.toBeInTheDocument();
    expect(services.auth.login).not.toHaveBeenCalled();
    expect(services.auth.logout).not.toHaveBeenCalled();
    await expectSqueezeReady();
  });

  it("已登录时打开带码链接：确认切换后先退出再用链接里的码登录", async () => {
    const user = userEvent.setup();
    const services = fakeServices({ authed: true });
    const order: string[] = [];
    const { login, logout } = services.auth;
    services.auth.logout = vi.fn(() => {
      order.push("logout");
      return logout();
    });
    services.auth.login = vi.fn((code: string) => {
      order.push(`login:${code}`);
      return login(code);
    });
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "DEMO-OTHER" });
    const prompt = await screen.findByRole("region", { name: "切换订阅" });
    await user.click(within(prompt).getByRole("button", { name: "切换" }));
    await waitFor(() => {
      expect(order).toEqual(["logout", "login:DEMO-OTHER"]);
    });
    await expectSqueezeReady();
    expect(screen.queryByRole("region", { name: "切换订阅" })).not.toBeInTheDocument();
  });

  it("确认切换但链接里的码无效：回到登录页并提示", async () => {
    const user = userEvent.setup();
    const services = fakeServices({ authed: true });
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "nope" });
    const prompt = await screen.findByRole("region", { name: "切换订阅" });
    await user.click(within(prompt).getByRole("button", { name: "切换" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("订阅码无效");
    expect(screen.getByLabelText("订阅码")).toBeInTheDocument();
  });

  it("带码链接里的码无效：回到登录页并提示", async () => {
    const services = fakeServices({ authed: false });
    renderWithApp(<AppRoutes />, { route: "/", services, initialCode: "nope" });
    expect(await screen.findByRole("alert")).toHaveTextContent("订阅码无效");
  });

  it("已登录访问 /login 或未知路径会回到妖币页", async () => {
    renderWithApp(<AppRoutes />, { route: "/login" });
    await expectSqueezeReady();
  });

  it("未知路径回到默认页", async () => {
    renderWithApp(<AppRoutes />, { route: "/whatever" });
    await expectSqueezeReady();
  });

  it("任何接口返回 401 都跳回登录页并说明原因", async () => {
    const { services } = renderWithApp(<AppRoutes />, { route: "/squeeze" });
    await expectSqueezeReady();
    services.setAuthed(false);
    await act(async () => {
      const fetchFn = queuedFetch(jsonResponse({ error: "unauthorized" }, { status: 401 }));
      await apiFetch("/api/blocks/squeeze", {}, { fetchFn }).catch((e: unknown) => {
        expect(e).toBeInstanceOf(UnauthorizedError);
      });
    });
    expect(await screen.findByLabelText("订阅码")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("会话已失效");
    expect(services.blockStore.getState().squeeze.status).toBe("idle");
  });

  it("退出登录", async () => {
    const user = userEvent.setup();
    const { services } = renderWithApp(<AppRoutes />, { route: "/squeeze" });
    await user.click(await screen.findByRole("button", { name: "退出" }));
    expect(await screen.findByLabelText("订阅码")).toBeInTheDocument();
    expect(services.auth.logout).toHaveBeenCalledTimes(1);
  });

  it("服务器连不上时给出重试入口", async () => {
    const user = userEvent.setup();
    const services = fakeServices();
    services.auth.fetchMe = () => Promise.reject(new Error("offline"));
    renderWithApp(<AppRoutes />, { route: "/squeeze", services });
    expect(await screen.findByText("无法连接服务器")).toBeInTheDocument();
    services.auth.fetchMe = () => Promise.resolve({ label: "x", expiresAtMs: null, maxDevices: 1, activeDevices: 1 });
    await user.click(screen.getByRole("button", { name: "重试" }));
    await expectSqueezeReady();
  });
});

describe("顶栏", () => {
  it("显示产品名、导航与订阅信息", async () => {
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    const banner = await screen.findByRole("banner");
    expect(within(banner).getByText("加密交易台")).toBeInTheDocument();
    expect(within(banner).getByRole("link", { name: "妖币雷达" })).toHaveAttribute("aria-current", "page");
    expect(within(banner).getByRole("link", { name: "BTC 终端" })).toBeInTheDocument();
    await waitFor(() => {
      expect(within(banner).getByText("演示订阅")).toBeInTheDocument();
    });
    expect(within(banner).getByText(/2027-01-11/)).toBeInTheDocument();
    expect(within(banner).getByText("2/3")).toBeInTheDocument();
  });

  it("切换主题并记住选择", async () => {
    const user = userEvent.setup();
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    expect(document.documentElement.dataset["theme"]).toBe("dark");
    await user.click(await screen.findByRole("button", { name: "切换到浅色主题" }));
    expect(document.documentElement.dataset["theme"]).toBe("light");
    expect(JSON.parse(window.localStorage.getItem(PREFS_KEY)!)).toMatchObject({ theme: "light" });
    await user.click(screen.getByRole("button", { name: "切换到深色主题" }));
    expect(document.documentElement.dataset["theme"]).toBe("dark");
  });

  it("字号 4 档缩放，到头后按钮禁用", async () => {
    const user = userEvent.setup();
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    const bigger = await screen.findByRole("button", { name: "放大字号" });
    const smaller = screen.getByRole("button", { name: "缩小字号" });
    expect(document.documentElement.dataset["scale"]).toBe("2");
    await user.click(bigger);
    await user.click(bigger);
    expect(document.documentElement.dataset["scale"]).toBe("4");
    expect(bigger).toBeDisabled();
    await user.click(smaller);
    await user.click(smaller);
    await user.click(smaller);
    expect(document.documentElement.dataset["scale"]).toBe("1");
    expect(smaller).toBeDisabled();
    expect(JSON.parse(window.localStorage.getItem(PREFS_KEY)!)).toMatchObject({ scale: 1 });
  });

  it("读取已保存的偏好", async () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "light", scale: 3 }));
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    await screen.findByRole("banner");
    expect(document.documentElement.dataset["theme"]).toBe("light");
    expect(document.documentElement.dataset["scale"]).toBe("3");
  });

  it("显示实时通道状态", async () => {
    const services = fakeServices({ live: "reconnecting" });
    renderWithApp(<AppRoutes />, { route: "/squeeze", services });
    expect(await screen.findByText("重连中 · 轮询兜底")).toBeInTheDocument();
    act(() => {
      services.liveStore.setState(() => "open");
    });
    expect(await screen.findByText("实时")).toBeInTheDocument();
  });
});

describe("其它页面", () => {
  it("导航里的「BTC 终端」可用：点击进入终端页并标为当前页", async () => {
    const user = userEvent.setup();
    renderWithApp(<AppRoutes />, { route: "/squeeze" });
    await user.click(await screen.findByRole("link", { name: "BTC 终端" }));
    expect(await screen.findByRole("heading", { name: "BTC 终端" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "BTC 终端" })).toHaveAttribute("aria-current", "page");
    expect(await screen.findByRole("region", { name: "价格梯度图" })).toBeInTheDocument();
  });

  it("默认页保持妖币雷达：未知路径不会落到终端页", async () => {
    renderWithApp(<AppRoutes />, { route: "/nope" });
    await expectSqueezeReady();
  });

  it("页脚固定显示免责声明", async () => {
    renderWithApp(<AppRoutes />, { route: "/terminal" });
    const footer = await screen.findByRole("contentinfo");
    expect(footer).toHaveTextContent("仅供研究，不构成投资建议");
  });
});
