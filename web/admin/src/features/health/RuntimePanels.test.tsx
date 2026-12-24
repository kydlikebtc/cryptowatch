import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Health } from "../../api/schemas.ts";
import { IngestPanel } from "./RuntimePanels.tsx";

type Ingest = Health["ingest"];

function show(ingest: Ingest): HTMLElement {
  render(<IngestPanel ingest={ingest} />);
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
    expect(panel).toHaveTextContent("最近 60 分钟（重启清零）：接受 3,597，拒绝 3（0.08%）");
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

  it.each<[string, Ingest, string]>([
    ["没有拒绝", { accepted: [{ block: "core", count: 7 }], rejected: [] }, "接受 7，拒绝 0（0.00%）"],
    [
      "全被拒绝",
      { accepted: [], rejected: [{ status: 401, error: "bad_signature", count: 5 }] },
      "接受 0，拒绝 5（100.00%）",
    ],
  ])("%s", (_name, ingest, text) => {
    expect(show(ingest)).toHaveTextContent(text);
  });

  it("这段时间没有推送时不算比例", () => {
    const panel = show({ accepted: [], rejected: [] });
    expect(panel).toHaveTextContent("最近 60 分钟没有收到推送");
    expect(panel).not.toHaveTextContent("%");
  });
});
