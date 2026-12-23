import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { getRecentLogs, setLogLevel } from "../../../src/lib/logger.ts";
import { jsonResponse } from "../../../src/test/http.ts";
import { renderAdmin } from "../test/render.tsx";
import { errorResponse, installServer, storageDump } from "../test/server.ts";

const TOKEN = "test-token-0123456789-0123456789-abcdef";
const LOGIN = "POST /admin/api/login";
const CODES = "GET /admin/api/codes";

const unauthorized = (): Response => errorResponse(401, "unauthorized");
const noContent = (): Response => jsonResponse(undefined, { status: 204 });

describe("登录闸门", () => {
  it("没有会话时只显示登录页，不渲染任何后台内容", async () => {
    installServer({ [CODES]: unauthorized });
    renderAdmin();
    expect(await screen.findByLabelText("管理口令")).toHaveAttribute("type", "password");
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
    expect(screen.queryByText(/会话已失效/)).not.toBeInTheDocument();
  });

  it("口令正确后进入原本要去的页面；口令只在请求体里出现", async () => {
    setLogLevel("debug");
    const server = installServer({ [CODES]: unauthorized, [LOGIN]: noContent });
    const { user } = renderAdmin("/versions");
    const input = await screen.findByLabelText("管理口令");
    await user.type(input, `  ${TOKEN} `);
    await user.click(screen.getByRole("button", { name: "登录" }));
    expect(await screen.findByRole("heading", { name: "规则版本", level: 1 })).toBeInTheDocument();
    const [call] = server.to(LOGIN);
    expect(call?.body).toEqual({ token: TOKEN });
    expect(call?.headers.get("Content-Type")).toBe("application/json");
    expect(server.calls.some((c) => c.url.includes(TOKEN))).toBe(false);
    expect(JSON.stringify(getRecentLogs())).not.toContain(TOKEN);
    expect(storageDump()).not.toContain(TOKEN);
  });

  it.each([
    [errorResponse(401, "invalid_token"), "口令不正确"],
    [errorResponse(429, "rate_limited", { "Retry-After": "540" }), "9 分钟后再试"],
    [errorResponse(429, "rate_limited"), "请稍后再试"],
    [errorResponse(403, "ip_not_allowed"), "来源不在白名单"],
    [errorResponse(500, "internal"), "internal"],
  ])("登录失败时说明原因（%#）", async (response, text) => {
    installServer({ [CODES]: unauthorized, [LOGIN]: () => response });
    const { user } = renderAdmin();
    await user.type(await screen.findByLabelText("管理口令"), "wrong");
    await user.click(screen.getByRole("button", { name: "登录" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("button", { name: "登录" })).toBeEnabled();
  });

  it("空口令不发请求", async () => {
    const server = installServer({ [CODES]: unauthorized });
    renderAdmin();
    await screen.findByLabelText("管理口令");
    expect(screen.getByRole("button", { name: "登录" })).toBeDisabled();
    expect(server.to(LOGIN)).toHaveLength(0);
  });

  it("使用途中会话失效会回到登录页并说明", async () => {
    const server = installServer();
    const { user } = renderAdmin();
    await screen.findByRole("heading", { name: "订阅码", level: 1 });
    server.on("GET /admin/api/versions", unauthorized);
    await user.click(screen.getByRole("link", { name: "规则版本" }));
    expect(await screen.findByText(/会话已失效/)).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  });

  it("连不上管理应用时给出重试", async () => {
    const server = installServer({
      [CODES]: () => {
        throw new TypeError("offline");
      },
    });
    const { user } = renderAdmin();
    expect(await screen.findByText(/无法连接管理应用/)).toBeInTheDocument();
    server.on(CODES, unauthorized);
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByLabelText("管理口令")).toBeInTheDocument();
  });
});

describe("外壳", () => {
  it("四个页面都能从导航进入，未知路径回到订阅码", async () => {
    installServer();
    const { user } = renderAdmin("/nope");
    expect(await screen.findByRole("heading", { name: "订阅码", level: 1 })).toBeInTheDocument();
    const nav = screen.getByRole("navigation");
    for (const name of ["在线会话", "数据健康", "规则版本", "订阅码"]) {
      await user.click(within(nav).getByRole("link", { name }));
      expect(await screen.findByRole("heading", { name, level: 1 })).toBeInTheDocument();
    }
  });

  it("退出登录后回到登录页", async () => {
    const server = installServer({ "POST /admin/api/logout": noContent });
    const { user } = renderAdmin();
    await user.click(await screen.findByRole("button", { name: "退出" }));
    expect(await screen.findByText("已退出登录。")).toBeInTheDocument();
    expect(server.to("POST /admin/api/logout")[0]?.headers.get("Content-Type")).toBe("application/json");
  });

  it("退出请求失败时留在页面并提示：会话可能还有效", async () => {
    installServer({ "POST /admin/api/logout": () => errorResponse(500, "internal") });
    const { user } = renderAdmin();
    await user.click(await screen.findByRole("button", { name: "退出" }));
    expect(await screen.findByText(/退出失败/)).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("navigation")).toBeInTheDocument();
    });
  });
});
