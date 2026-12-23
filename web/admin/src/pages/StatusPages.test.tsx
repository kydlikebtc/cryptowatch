import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "../../../src/test/http.ts";
import type { ArchiveState } from "../api/schemas.ts";
import { ADMIN_CONFIG } from "../config.ts";
import { renderAdmin } from "../test/render.tsx";
import { health, versions } from "../test/samples.ts";
import { errorResponse, installServer } from "../test/server.ts";

const HEALTH = "GET /admin/api/health";

afterEach(() => {
  vi.useRealTimers();
});

describe("数据健康", () => {
  it("每个块按相对周期的延迟分级，没收到的单独标出", async () => {
    installServer();
    renderAdmin("/health");
    const panel = await screen.findByRole("region", { name: "数据块" });
    expect(within(panel).getByRole("row", { name: /^core/ })).toHaveTextContent("正常");
    const market = within(panel).getByRole("row", { name: /market/ });
    expect(market).toHaveTextContent("延迟");
    expect(market).toHaveTextContent("1.8×");
    expect(within(panel).getByRole("row", { name: /options/ })).toHaveTextContent("过期");
    expect(within(panel).getByRole("row", { name: /score/ })).toHaveTextContent("未收到");
    expect(within(panel).getByRole("row", { name: /^core/ })).toHaveTextContent("2.0 KB");
  });

  it("数据源、连接数、写入口计数与归档", async () => {
    installServer();
    renderAdmin("/health");
    const sources = await screen.findByRole("region", { name: "数据源" });
    const rows = within(sources).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("calendar"); // 出问题的排最前
    expect(rows[1]).toHaveTextContent("http_403");
    expect(rows[1]).toHaveTextContent("从未成功");
    expect(screen.getByRole("region", { name: "实时连接" })).toHaveTextContent("4 / 200");
    const ingest = screen.getByRole("region", { name: "写入口计数" });
    expect(within(ingest).getByRole("row", { name: /bad_signature/ })).toHaveTextContent("3");
    const archive = screen.getByRole("region", { name: "快照归档" });
    expect(archive).toHaveTextContent("120");
    expect(archive).toHaveTextContent("5.0 MB");
  });

  it.each<[ArchiveState, string]>([
    ["disabled", "没有启用"],
    ["missing", "还没有数据"],
    ["unsupported", "不是 SQLite"],
    ["error", "读不出来"],
  ])("归档状态 %s", async (state, text) => {
    const body = health();
    const archive = { ...body.archive, state, rows: null, bytes: null, blocks: [] };
    installServer({ [HEALTH]: () => jsonResponse({ ...body, archive }) });
    renderAdmin("/health");
    expect(await screen.findByRole("region", { name: "快照归档" })).toHaveTextContent(text);
  });

  it("没有数据源、没有计数时给空状态", async () => {
    const empty = { ...health(), sources: [], ingest: { accepted: [], rejected: [] } };
    installServer({ [HEALTH]: () => jsonResponse(empty) });
    renderAdmin("/health");
    expect(await screen.findByText("没有块上报数据源")).toBeInTheDocument();
    expect(screen.getByText("本次启动以来还没有收到推送")).toBeInTheDocument();
  });

  it("定时刷新；某次失败时保留旧数据并提示，恢复后提示消失", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const server = installServer();
    renderAdmin("/health");
    await screen.findByRole("region", { name: "数据块" });
    server.on(HEALTH, () => errorResponse(503, "storage_unavailable"));
    await act(() => vi.advanceTimersByTimeAsync(ADMIN_CONFIG.healthPollMs));
    expect(await screen.findByText(/刷新失败/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "数据块" })).toBeInTheDocument();
    server.on(HEALTH, () => jsonResponse(health()));
    await act(() => vi.advanceTimersByTimeAsync(ADMIN_CONFIG.healthPollMs));
    expect(screen.queryByText(/刷新失败/)).not.toBeInTheDocument();
  });

  it("离开页面后不再轮询", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const server = installServer();
    const { unmount } = renderAdmin("/health");
    await screen.findByRole("region", { name: "数据块" });
    const before = server.to(HEALTH).length;
    unmount();
    await vi.advanceTimersByTimeAsync(ADMIN_CONFIG.healthPollMs * 3);
    expect(server.to(HEALTH)).toHaveLength(before);
  });
});

describe("规则版本", () => {
  it("线上与影子评分、当前版本、历史版本", async () => {
    installServer();
    renderAdmin("/versions");
    const scorer = await screen.findByRole("region", { name: "评分版本" });
    expect(scorer).toHaveTextContent("baseline-1");
    expect(scorer).toHaveTextContent("fs-2");
    expect(scorer).toHaveTextContent("没有影子版本");
    const current = screen.getByRole("region", { name: "当前版本" });
    expect(within(current).getByRole("row", { name: /schema_version/ })).toHaveTextContent("score/1.0.0");
    const history = screen.getByRole("region", { name: "历史版本" });
    expect(within(history).getByRole("row", { name: /baseline-0/ })).toBeInTheDocument();
  });

  it("还没收到评分块、没有历史时给空状态", async () => {
    const empty = {
      ...versions(),
      blocks: [],
      scorer: { factor_set_version: null, live: null, shadow: null },
      history: [],
    };
    installServer({ "GET /admin/api/versions": () => jsonResponse(empty) });
    renderAdmin("/versions");
    expect(await screen.findByText("还没有收到评分块")).toBeInTheDocument();
    expect(screen.getByText("还没有收到任何块")).toBeInTheDocument();
    expect(screen.getByText("没有被替换过的版本")).toBeInTheDocument();
  });

  it("首次加载失败时可以重试", async () => {
    const server = installServer({
      "GET /admin/api/versions": () => errorResponse(500, "internal"),
    });
    const { user } = renderAdmin("/versions");
    expect(await screen.findByRole("alert")).toHaveTextContent("internal");
    server.on("GET /admin/api/versions", () => jsonResponse(versions()));
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("region", { name: "评分版本" })).toBeInTheDocument();
  });
});
