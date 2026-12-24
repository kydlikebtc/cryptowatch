import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { getRecentLogs, setLogLevel } from "../../../src/lib/logger.ts";
import { jsonResponse } from "../../../src/test/http.ts";
import { renderAdmin } from "../test/render.tsx";
import { NOW, adminAudit, codes } from "../test/samples.ts";
import { errorResponse, installServer, storageDump } from "../test/server.ts";

const CREATE = "POST /admin/api/codes";
const PLAIN = "CD-AAAA-BBBB";
const PLAIN_2 = "CD-CCCC-DDDD";

function issued(...plaintexts: string[]): Response {
  const rows = plaintexts.map((code, index) => ({
    id: 40 + index,
    code,
    label: "丁组",
    expires_ms: NOW,
    max_devices: 2,
  }));
  return jsonResponse({ codes: rows }, { status: 201 });
}

async function openPage() {
  const view = renderAdmin("/codes");
  const list = await screen.findByRole("region", { name: "全部订阅码" });
  await within(list).findByRole("row", { name: /甲组/ });
  return { ...view, list };
}

describe("订阅码列表", () => {
  it("显示状态、到期、设备数与备注；已吊销的只能恢复", async () => {
    installServer();
    const { list } = await openPage();
    const active = within(list).getByRole("row", { name: /甲组/ });
    expect(active).toHaveTextContent("有效");
    expect(active).toHaveTextContent("2/3");
    expect(active).toHaveTextContent("首批");
    expect(active).toHaveTextContent("还剩 27 天");
    const expired = within(list).getByRole("row", { name: /乙组/ });
    expect(expired).toHaveTextContent("已过期");
    expect(within(expired).getByRole("button", { name: "延期 #2" })).toBeInTheDocument();
    const revoked = within(list).getByRole("row", { name: /丙组/ });
    expect(revoked).toHaveTextContent("已吊销");
    const actions = within(revoked).getAllByRole("button");
    expect(actions.map((button) => button.textContent)).toEqual(["恢复"]);
  });

  it("按状态与文字筛选", async () => {
    installServer();
    const { user, list } = await openPage();
    await user.selectOptions(within(list).getByLabelText("状态"), "expired");
    expect(within(list).queryByRole("row", { name: /甲组/ })).not.toBeInTheDocument();
    expect(within(list).getByRole("row", { name: /乙组/ })).toBeInTheDocument();
    await user.selectOptions(within(list).getByLabelText("状态"), "all");
    await user.type(within(list).getByLabelText("搜索"), "首批");
    expect(within(list).getAllByRole("row")).toHaveLength(2); // 表头 + 甲组
    await user.type(within(list).getByLabelText("搜索"), "没有这个");
    expect(within(list).getByText("没有符合条件的订阅码")).toBeInTheDocument();
  });

  it("读取失败时说明原因并可重试", async () => {
    const server = installServer();
    server.on("GET /admin/api/audit/admin", () => errorResponse(503, "storage_unavailable"));
    const { user } = renderAdmin("/codes");
    const audit = await screen.findByRole("region", { name: "管理操作审计" });
    expect(await within(audit).findByRole("alert")).toHaveTextContent("数据库暂时不可用");
    server.on("GET /admin/api/audit/admin", () => jsonResponse(adminAudit()));
    await user.click(within(audit).getByRole("button", { name: "重试" }));
    expect(await within(audit).findByText("延期")).toBeInTheDocument();
  });

  it("响应结构不对时报错而不是白屏", async () => {
    const server = installServer();
    server.on("GET /admin/api/audit/admin", () => jsonResponse({ entries: "?" }));
    renderAdmin("/codes");
    const audit = await screen.findByRole("region", { name: "管理操作审计" });
    expect(await within(audit).findByRole("alert")).toHaveTextContent("格式不对");
  });
});

describe("发码", () => {
  it("明文只显示这一次：不进日志与存储，清除后找不回来", async () => {
    setLogLevel("debug");
    const server = installServer({ [CREATE]: () => issued(PLAIN, PLAIN_2) });
    const { user } = await openPage();
    await user.type(screen.getByLabelText("标签"), " 丁组 ");
    await user.clear(screen.getByLabelText("数量"));
    await user.type(screen.getByLabelText("数量"), "2");
    await user.type(screen.getByLabelText("备注"), "试用");
    await user.click(screen.getByRole("button", { name: "生成订阅码" }));

    const panel = await screen.findByRole("region", { name: "新生成的订阅码" });
    expect(within(panel).getByText(PLAIN)).toBeInTheDocument();
    expect(panel).toHaveTextContent("只显示这一次");
    expect(server.to(CREATE)[0]?.body).toEqual({
      label: "丁组",
      days: 30,
      devices: 3,
      count: 2,
      note: "试用",
    });
    await waitFor(() => {
      expect(server.to("GET /admin/api/codes").length).toBeGreaterThanOrEqual(3); // 探测 + 首次 + 发码后刷新
    });
    expect(JSON.stringify(getRecentLogs())).not.toContain(PLAIN);
    expect(storageDump()).not.toContain(PLAIN);

    // 切到别的页面再回来，没清除之前还在：误点导航不至于丢码。
    await user.click(screen.getByRole("link", { name: "规则版本" }));
    await screen.findByRole("heading", { name: "规则版本", level: 1 });
    await user.click(screen.getByRole("link", { name: "订阅码" }));
    expect(await screen.findByText(PLAIN)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "已保存，清除" }));
    await user.click(screen.getByRole("button", { name: "确认清除" }));
    expect(screen.queryByText(PLAIN)).not.toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(PLAIN_2);
  });

  it("复制单个与全部", async () => {
    installServer({ [CREATE]: () => issued(PLAIN, PLAIN_2) });
    const { user } = await openPage();
    await user.type(screen.getByLabelText("标签"), "丁组");
    await user.click(screen.getByRole("button", { name: "生成订阅码" }));
    await user.click(await screen.findByRole("button", { name: "复制 #40" }));
    expect(await window.navigator.clipboard.readText()).toBe(PLAIN);
    await user.click(screen.getByRole("button", { name: "复制全部" }));
    expect(await window.navigator.clipboard.readText()).toBe(`${PLAIN}\n${PLAIN_2}`);
    expect(await screen.findByText("已复制 2 个")).toBeInTheDocument();
    vi.spyOn(window.navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied"));
    await user.click(screen.getByRole("button", { name: "复制全部" }));
    expect(await screen.findByText(/复制失败/)).toBeInTheDocument();
  });

  it.each([
    ["标签", "", "请填写标签"],
    ["有效天数", "0", "有效天数要在 1 到 3650 之间"],
    ["有效天数", "1.5", "有效天数要填正整数"],
    ["设备上限", "101", "设备上限要在 1 到 100 之间"],
    ["数量", "1001", "数量要在 1 到 1000 之间"],
  ])("%s 填 %j 时不发请求", async (field, value, message) => {
    const server = installServer();
    const { user } = await openPage();
    if (field !== "标签") await user.type(screen.getByLabelText("标签"), "丁组");
    await user.clear(screen.getByLabelText(field));
    if (value !== "") await user.type(screen.getByLabelText(field), value);
    await user.click(screen.getByRole("button", { name: "生成订阅码" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(server.to(CREATE)).toHaveLength(0);
  });

  it("服务端拒绝时保留已填内容", async () => {
    installServer({ [CREATE]: () => errorResponse(503, "audit_unavailable") });
    const { user } = await openPage();
    await user.type(screen.getByLabelText("标签"), "丁组");
    await user.click(screen.getByRole("button", { name: "生成订阅码" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("审计写不进去，操作没有执行");
    expect(screen.getByLabelText("标签")).toHaveValue("丁组");
  });
});

describe("吊销与延期", () => {
  it("吊销要确认两步，完成后刷新列表与审计", async () => {
    const server = installServer({
      "POST /admin/api/codes/1/revoke": () => jsonResponse({ ok: true, sessions_kicked: 2 }),
    });
    const { user, list } = await openPage();
    const route = "POST /admin/api/codes/1/revoke";
    await user.click(within(list).getByRole("button", { name: "吊销 #1" }));
    expect(server.to(route)).toHaveLength(0);
    await user.click(within(list).getByRole("button", { name: "取消" }));
    await user.click(within(list).getByRole("button", { name: "吊销 #1" }));
    const auditsBefore = server.to("GET /admin/api/audit/admin").length;
    await user.click(within(list).getByRole("button", { name: "确认吊销 #1" }));
    expect(await screen.findByText("已吊销 #1，踢下线 2 个会话")).toBeInTheDocument();
    expect(server.to(route)).toHaveLength(1);
    await waitFor(() => {
      expect(server.to("GET /admin/api/audit/admin").length).toBeGreaterThan(auditsBefore);
    });
  });

  it("延期填天数，列表随之刷新", async () => {
    const route = "POST /admin/api/codes/2/extend";
    const server = installServer({ [route]: () => jsonResponse({ ok: true, expires_ms: NOW }) });
    const { user, list } = await openPage();
    await user.click(within(list).getByRole("button", { name: "延期 #2" }));
    const days = within(list).getByLabelText("延期天数");
    expect(days).toHaveValue("30");
    await user.clear(days);
    await user.type(days, "x");
    await user.click(within(list).getByRole("button", { name: "确认延期 #2" }));
    expect(server.to(route)).toHaveLength(0);
    expect(within(list).getByRole("alert")).toHaveTextContent("延期天数要填正整数");
    await user.clear(days);
    await user.type(days, "7");
    server.on("GET /admin/api/codes", () => {
      const [first, second, third] = codes().codes;
      return jsonResponse({ now_ms: NOW, codes: [first, { ...second, state: "active" }, third] });
    });
    await user.click(within(list).getByRole("button", { name: "确认延期 #2" }));
    expect(server.to(route)[0]?.body).toEqual({ days: 7 });
    await waitFor(() => {
      expect(within(list).getByRole("row", { name: /乙组/ })).toHaveTextContent("有效");
    });
  });

  it("操作失败时说明原因", async () => {
    installServer({
      "POST /admin/api/codes/1/revoke": () => errorResponse(404, "code_not_found"),
    });
    const { user, list } = await openPage();
    await user.click(within(list).getByRole("button", { name: "吊销 #1" }));
    await user.click(within(list).getByRole("button", { name: "确认吊销 #1" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("订阅码不存在");
  });
});

describe("修改", () => {
  const route = "POST /admin/api/codes/1/edit";
  const edited = { ok: true, label: "甲组", note: "首批", max_devices: 1, active_devices: 2 };

  async function openEdit() {
    const view = await openPage();
    await view.user.click(within(view.list).getByRole("button", { name: "修改 #1" }));
    const field = (name: string) => within(view.list).getByLabelText(`${name} #1`);
    const submit = () =>
      view.user.click(within(view.list).getByRole("button", { name: "确认修改 #1" }));
    return { ...view, field, submit };
  }

  it("只提交改过的项；调低上限后说明现有设备下次登录才踢", async () => {
    const server = installServer({ [route]: () => jsonResponse(edited) });
    const { user, field, submit } = await openEdit();
    expect(field("设备上限")).toHaveValue("3");
    expect(field("标签")).toHaveValue("甲组");
    expect(field("备注")).toHaveValue("首批");
    await user.clear(field("设备上限"));
    await user.type(field("设备上限"), "1");
    const auditsBefore = server.to("GET /admin/api/audit/admin").length;
    await submit();
    expect(server.to(route)[0]?.body).toEqual({ devices: 1 });
    expect(await screen.findByText(/^已修改 #1/)).toHaveTextContent(
      "现有 2 台超过新上限 1，多出的在下次登录时才会踢",
    );
    await waitFor(() => {
      expect(server.to("GET /admin/api/audit/admin").length).toBeGreaterThan(auditsBefore);
    });
  });

  it("可以清空备注；没有超过上限时不提踢人", async () => {
    const server = installServer({
      [route]: () => jsonResponse({ ...edited, note: null, max_devices: 3 }),
    });
    const { user, field, submit } = await openEdit();
    await user.clear(field("备注"));
    await submit();
    expect(server.to(route)[0]?.body).toEqual({ note: "" });
    expect(await screen.findByText("已修改 #1")).toBeInTheDocument();
  });

  it("命令行设的上限比网页允许的大：没碰它就照样能改别的", async () => {
    const list = codes();
    const big = { ...list, codes: list.codes.map((code) => ({ ...code, max_devices: 150 })) };
    const server = installServer({
      "GET /admin/api/codes": () => jsonResponse(big),
      [route]: () => jsonResponse({ ...edited, label: "新名字", max_devices: 150 }),
    });
    const { user, field, submit } = await openEdit();
    await user.clear(field("标签"));
    await user.type(field("标签"), "新名字");
    await submit();
    expect(server.to(route)[0]?.body).toEqual({ label: "新名字" });
  });

  it.each([
    ["设备上限", "101", "设备上限要在 1 到 100 之间"],
    ["标签", " ", "请填写标签"],
    ["标签", "甲组 ", "没有改动"],
  ])("%s 改成 %j 时不发请求", async (name, value, message) => {
    const server = installServer();
    const { user, list, field, submit } = await openEdit();
    await user.clear(field(name));
    await user.type(field(name), value);
    await submit();
    expect(within(list).getByRole("alert")).toHaveTextContent(message);
    expect(server.to(route)).toHaveLength(0);
    await user.click(within(list).getByRole("button", { name: "取消" }));
    expect(within(list).getByRole("button", { name: "修改 #1" })).toBeInTheDocument();
  });
});

describe("恢复", () => {
  const route = "POST /admin/api/codes/3/restore";

  it("要确认两步，说明设备需要重新登录", async () => {
    const server = installServer({
      [route]: () => jsonResponse({ ok: true, state: "active", expires_ms: NOW }),
    });
    const { user, list } = await openPage();
    await user.click(within(list).getByRole("button", { name: "恢复 #3" }));
    expect(server.to(route)).toHaveLength(0);
    await user.click(within(list).getByRole("button", { name: "确认恢复 #3" }));
    expect(await screen.findByText(/^已恢复 #3/)).toHaveTextContent("重新登录");
    expect(server.to(route)).toHaveLength(1);
  });

  it("恢复的是已过期的码时提醒还要延期", async () => {
    installServer({
      [route]: () => jsonResponse({ ok: true, state: "expired", expires_ms: NOW }),
    });
    const { user, list } = await openPage();
    await user.click(within(list).getByRole("button", { name: "恢复 #3" }));
    await user.click(within(list).getByRole("button", { name: "确认恢复 #3" }));
    expect(await screen.findByText(/^已恢复 #3/)).toHaveTextContent("已过期，延期后才能用");
  });
});

describe("管理操作审计", () => {
  it("显示动作、对象、结果；只记到开始的标成结果未知", async () => {
    installServer();
    await openPage();
    const audit = screen.getByRole("region", { name: "管理操作审计" });
    const extend = await within(audit).findByRole("row", { name: /延期/ });
    expect(extend).toHaveTextContent("code:1");
    expect(extend).toHaveTextContent("days=30");
    expect(extend).toHaveTextContent("成功");
    expect(within(audit).getByRole("row", { name: /吊销/ })).toHaveTextContent("结果未知");
    const edit = within(audit).getByRole("row", { name: /修改/ });
    expect(edit).toHaveTextContent("devices=1 devices_before=3");
    expect(edit).toHaveTextContent("命令行"); // 来源不是 IP
    expect(within(audit).getByRole("row", { name: /恢复/ })).toHaveTextContent("没有变化");
  });
});
