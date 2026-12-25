import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Health } from "../../api/schemas.ts";
import { fmtDateTime } from "../../../../src/lib/format.ts";
import { NOW } from "../../test/samples.ts";
import { IngestPanel } from "./RuntimePanels.tsx";

type Ingest = Health["ingest"];
type Counts = Pick<Ingest, "accepted" | "rejected">;

const SINCE_MS = NOW - 20 * 60_000;

function show(counts: Counts, window: Partial<Ingest> = {}): HTMLElement {
  render(<IngestPanel ingest={{ window_min: 60, since_ms: SINCE_MS, ...counts, ...window }} />);
  return screen.getByRole("region", { name: "写入口计数" });
}

function cells(panel: HTMLElement): readonly (readonly (string | null)[])[] {
  const [, ...rows] = within(panel).getAllByRole("row"); // 第一行是表头
  return rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
}

describe("写入口计数", () => {
  it("写明时间窗，给出接受与拒绝的次数和各自占比；拒绝排在前面", () => {
    const panel = show({
      accepted: [
        { block: "core", count: 40 },
        { block: "price", count: 3_557 },
      ],
      rejected: [{ status: 401, error: "bad_signature", count: 3 }],
    });
    expect(panel).toHaveTextContent(
      `最近 60 分钟，自 ${fmtDateTime(SINCE_MS)} 起（重启清零）：接受 3,597，拒绝 3（0.08%）`,
    );
    expect(cells(panel)).toEqual([
      ["拒绝 401", "bad_signature", "3", "0.08%"],
      ["接受", "core", "40", "1.11%"],
      ["接受", "实时价", "3,557", "98.81%"],
    ]);
  });

  it("有拒绝但比例极小时不显示成 0%，有别的结果时也不显示成 100%", () => {
    const panel = show({
      accepted: [{ block: "price", count: 99_999 }],
      rejected: [{ status: 409, error: "replayed", count: 1 }],
    });
    expect(panel).toHaveTextContent("拒绝 1（<0.01%）");
    expect(cells(panel).map((row) => row[3])).toEqual(["<0.01%", ">99.99%"]);
  });

  it.each<[string, Counts, string]>([
    ["没有拒绝", { accepted: [{ block: "core", count: 7 }], rejected: [] }, "接受 7，拒绝 0（0.00%）"],
    [
      "全被拒绝",
      { accepted: [], rejected: [{ status: 401, error: "bad_signature", count: 5 }] },
      "接受 0，拒绝 5（100.00%）",
    ],
  ])("%s", (_name, counts, text) => {
    expect(show(counts)).toHaveTextContent(text);
  });

  it("这段时间没有推送时不算比例", () => {
    const panel = show({ accepted: [], rejected: [] });
    expect(panel).toHaveTextContent("最近 60 分钟没有收到推送");
    expect(panel).not.toHaveTextContent("%");
  });

  it("时间窗与起点跟着中继给的走，页面不写死", () => {
    const panel = show({ accepted: [{ block: "core", count: 7 }], rejected: [] }, { window_min: 15, since_ms: NOW - 60_000 });
    expect(panel).toHaveTextContent(`最近 15 分钟，自 ${fmtDateTime(NOW - 60_000)} 起（重启清零）`);
    expect(panel).not.toHaveTextContent("60 分钟");
  });

  it("空状态同样用中继给的时间窗", () => {
    expect(show({ accepted: [], rejected: [] }, { window_min: 15 })).toHaveTextContent("最近 15 分钟没有收到推送");
  });
});
