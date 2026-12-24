import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { fmtDateTime } from "../../../src/lib/format.ts";
import { jsonResponse } from "../../../src/test/http.ts";
import type { Ops } from "../api/schemas.ts";
import { renderAdmin } from "../test/render.tsx";
import { NOW, health, ops } from "../test/samples.ts";
import { installServer } from "../test/server.ts";

const HEALTH = "GET /admin/api/health";
const MIN = 60_000;

/** 打开数据健康页，返回某个面板。 */
async function open(changes: Partial<Ops>, name = "运维告警"): Promise<HTMLElement> {
  installServer({ [HEALTH]: () => jsonResponse({ ...health(), ops: { ...ops(), ...changes } }) });
  renderAdmin("/health");
  return screen.findByRole("region", { name });
}

describe("数据健康：运维告警", () => {
  it("进行中的告警写明是什么、多严重、从什么时候开始", async () => {
    const panel = await open({});
    const row = within(panel).getByRole("row", { name: /数据块停更：行情服务/ });
    expect(row).toHaveTextContent("告警");
    expect(row).toHaveTextContent("最久 12 分钟没有更新");
    expect(row).toHaveTextContent("9 分钟前");
    expect(panel).toHaveTextContent("推送到 Telegram、飞书");
    expect(panel).toHaveTextContent("心跳正常");
    expect(within(panel).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("没有进行中的告警", async () => {
    expect(await open({ open: [] })).toHaveTextContent("没有进行中的告警");
  });

  it("没有配置渠道时说清楚只记在哪里", async () => {
    const panel = await open({ channels: [], heartbeat: "off" });
    expect(panel).toHaveTextContent("没有配置推送渠道，只记在这里与日志里");
    expect(panel).toHaveTextContent("没有配置心跳");
  });

  it.each<[Ops["state"], string]>([
    ["stopped", "没有在运行"],
    ["stalled", "超过 2 分钟没有判断成功"],
  ])("判断本身出了问题（%s）要醒目", async (state, text) => {
    const panel = await open({ state });
    expect(within(panel).getByRole("alert")).toHaveTextContent(text);
  });

  it("关掉时只说明没有启用", async () => {
    const panel = await open({ state: "off", open: [] });
    expect(panel).toHaveTextContent("没有启用");
    expect(panel).not.toHaveTextContent("没有进行中的告警");
  });

  it("渠道或心跳一直发不出去时提示", async () => {
    const panel = await open({
      channels: [{ name: "feishu", failing: true }],
      heartbeat: "failing",
    });
    expect(panel).toHaveTextContent("飞书最近一直发送失败");
    expect(panel).toHaveTextContent("心跳发不出去");
  });

  it("最近恢复的告警：开始、恢复与持续多久", async () => {
    const panel = await open({}, "最近恢复的告警");
    const row = within(panel).getByRole("row", { name: /有人在试订阅码/ });
    expect(row).toHaveTextContent(fmtDateTime(NOW - 300 * MIN));
    expect(row).toHaveTextContent("25 分钟");
  });

  it.each<[Ops["recent"], string]>([
    [[], "还没有恢复过的告警"],
    [null, "告警记录读不出来"],
  ])("没有历史与读不出历史分开说", async (recent, text) => {
    expect(await open({ recent }, "最近恢复的告警")).toHaveTextContent(text);
  });
});

describe("数据健康：备份与磁盘", () => {
  const backup = ops().backup;

  it("上次备份的时间与结果", async () => {
    const panel = await open({}, "上次备份");
    expect(panel).toHaveTextContent("3 小时前");
    expect(panel).toHaveTextContent("成功");
  });

  it("失败时写明几项、上次成功是什么时候、哪些库变小了", async () => {
    const failed = {
      ...backup, ok: false, failures: 2, shrunk: ["market"], last_ok_ms: NOW - 27 * 60 * MIN,
    };
    const panel = await open({ backup: failed }, "上次备份");
    expect(panel).toHaveTextContent("失败 2 项");
    expect(panel).toHaveTextContent("1 天前");
    expect(panel).toHaveTextContent("market");
  });

  it.each<[Ops["backup"]["state"], string]>([
    ["off", "没有设置备份状态文件"],
    ["missing", "还没有备份记录"],
    ["unreadable", "备份状态文件读不出来"],
  ])("备份状态 %s", async (state, text) => {
    const empty = { ...backup, state, finished_ms: null, ok: false, last_ok_ms: null };
    expect(await open({ backup: empty }, "上次备份")).toHaveTextContent(text);
  });

  it("磁盘剩余", async () => {
    const panel = await open({}, "磁盘空间");
    const row = within(panel).getByRole("row", { name: /数据目录/ });
    expect(row).toHaveTextContent("40.00 GB");
    expect(row).toHaveTextContent("40.0%");
  });

  it("磁盘读不出来", async () => {
    expect(await open({ disks: null }, "磁盘空间")).toHaveTextContent("磁盘空间读不出来");
  });
});
