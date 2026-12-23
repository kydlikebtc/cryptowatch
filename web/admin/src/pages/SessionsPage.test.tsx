import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { jsonResponse } from "../../../src/test/http.ts";
import { renderAdmin } from "../test/render.tsx";
import { loginAudit, sessions } from "../test/samples.ts";
import { errorResponse, installServer } from "../test/server.ts";

const KICK = "POST /admin/api/sessions/11/kick";

describe("在线会话", () => {
  it("列出会话并标出在线的", async () => {
    installServer();
    renderAdmin("/sessions");
    const panel = await screen.findByRole("region", { name: "会话" });
    const online = await within(panel).findByRole("row", { name: /browser-a/ });
    expect(online).toHaveTextContent("在线");
    expect(online).toHaveTextContent("203.0.113.7");
    expect(within(panel).getByRole("row", { name: /browser-b/ })).toHaveTextContent("5 小时前");
  });

  it("从订阅码页带着编号进来时只看这个码，可以取消筛选", async () => {
    const server = installServer();
    const { user } = renderAdmin("/codes");
    await user.click(await screen.findByRole("link", { name: "查看 #1 的会话" }));
    expect(await screen.findByText("只看订阅码 #1")).toBeInTheDocument();
    expect(server.to("GET /admin/api/sessions")[0]?.url).toBe("/admin/api/sessions?code_id=1");
    await user.click(screen.getByRole("link", { name: "看全部" }));
    expect(screen.queryByText("只看订阅码 #1")).not.toBeInTheDocument();
    expect(server.to("GET /admin/api/sessions").at(-1)?.url).toBe("/admin/api/sessions");
  });

  it("地址栏里的编号不合法时当作没有筛选", async () => {
    const server = installServer();
    renderAdmin("/sessions?code_id=abc");
    await screen.findByRole("row", { name: /browser-b/ });
    expect(server.to("GET /admin/api/sessions")[0]?.url).toBe("/admin/api/sessions");
  });

  it("踢出要确认两步，完成后刷新", async () => {
    const server = installServer({ [KICK]: () => jsonResponse({ ok: true }) });
    const { user } = renderAdmin("/sessions");
    await user.click(await screen.findByRole("button", { name: "踢出 #11" }));
    expect(server.to(KICK)).toHaveLength(0);
    server.on("GET /admin/api/sessions", () => jsonResponse({ ...sessions(), sessions: [] }));
    await user.click(screen.getByRole("button", { name: "确认踢出 #11" }));
    expect(await screen.findByText("已踢出会话 #11")).toBeInTheDocument();
    expect(await screen.findByText("没有会话")).toBeInTheDocument();
  });

  it("会话已经不在时说明", async () => {
    installServer({ [KICK]: () => errorResponse(404, "session_not_found") });
    const { user } = renderAdmin("/sessions");
    await user.click(await screen.findByRole("button", { name: "踢出 #11" }));
    await user.click(screen.getByRole("button", { name: "确认踢出 #11" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("会话不存在");
  });
});

describe("登录审计", () => {
  it("疑似共享提示与登录记录", async () => {
    installServer();
    renderAdmin("/sessions");
    const panel = await screen.findByRole("region", { name: "登录审计" });
    const hint = await within(panel).findByRole("list", { name: "疑似共享" });
    expect(within(hint).getAllByRole("listitem")).toHaveLength(1);
    expect(hint).toHaveTextContent("甲组");
    expect(hint).toHaveTextContent("5 个不同来源");
    expect(within(panel).getByRole("row", { name: /browser-a/ })).toHaveTextContent("成功");
    const failed = within(panel).getByRole("row", { name: /browser-c/ });
    expect(failed).toHaveTextContent("订阅码无效");
  });

  it("切换时间范围；截断时写明总数", async () => {
    const server = installServer();
    const { user } = renderAdmin("/sessions");
    const panel = await screen.findByRole("region", { name: "登录审计" });
    await within(panel).findByRole("row", { name: /browser-a/ });
    const audit = loginAudit();
    server.on("GET /admin/api/audit/logins", () =>
      jsonResponse({
        ...audit,
        hours: 168,
        total: 9000,
        truncated: true,
        sharing: { window_h: 24, codes: [] },
      }),
    );
    await user.selectOptions(within(panel).getByLabelText("时间范围"), "168");
    expect(await within(panel).findByText(/共 9,000 条，只显示最近 2 条/)).toBeInTheDocument();
    expect(server.to("GET /admin/api/audit/logins").at(-1)?.url).toBe(
      "/admin/api/audit/logins?hours=168",
    );
    expect(within(panel).queryByRole("list", { name: "疑似共享" })).not.toBeInTheDocument();
  });
});
