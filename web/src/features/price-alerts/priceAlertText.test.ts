import { describe, expect, it } from "vitest";

import { fmtDateTime } from "../../lib/format.ts";
import type { FiredAlert, Found } from "./priceAlertModel.ts";
import { firedText, foundText, planNotes, targetText } from "./priceAlertText.ts";

const MS = 1_797_674_400_000;

function fired(target: number, patch: Partial<FiredAlert> = {}, found: Found = { kind: "live" }): FiredAlert {
  const fact = { ms: MS, foundMs: MS, price: target + 12.5, found, seen: false };
  return { id: `a${target}`, target, side: "up", note: null, setMs: MS - 1000, fired: fact, ...patch };
}

describe("到价提醒的文字", () => {
  it("价位与方向", () => {
    expect(targetText({ side: "up", target: 100_000 })).toBe("涨到 100,000");
    expect(targetText({ side: "down", target: 97_274.7 })).toBe("跌到 97,274.7");
  });

  it("触发时写明什么时候、当时什么价", () => {
    expect(firedText(fired(100_000).fired)).toBe(`${fmtDateTime(MS)} 触发，当时 100,012.50`);
  });

  it.each<[Found, string | null]>([
    [{ kind: "live" }, null],
    [{ kind: "opened" }, "打开页面时已经越过"],
    [{ kind: "gap", gapMs: 45_900 }, "中间有 45 秒没收到价格，恢复时已经越过"],
    [{ kind: "gap", gapMs: 185_000 }, "中间有 3 分钟没收到价格，恢复时已经越过"],
    [{ kind: "gap", gapMs: 7_300_000 }, "中间有 2 小时没收到价格，恢复时已经越过"],
    [{ kind: "gap", gapMs: 200_000_000 }, "中间有 2 天没收到价格，恢复时已经越过"],
  ])("怎么发现的：%o", (found, text) => {
    expect(foundText(found)).toBe(text);
  });
});

describe("浏览器通知", () => {
  it("标题写到了什么价位；正文写时刻、价格、价位来历与是不是中断后才发现", () => {
    const alert = fired(100_000, { note: "裸 POC（月）" }, { kind: "gap", gapMs: 180_000 });
    expect(planNotes([alert], "BTC", 3)).toEqual([
      {
        title: "到价提醒 · BTC 涨到 100,000",
        body: `${fmtDateTime(MS)} 触发，当时 100,012.50\n裸 POC（月）\n中间有 3 分钟没收到价格，恢复时已经越过`,
        tag: "price-alert:a100000",
      },
    ]);
  });

  it("一次到价太多时合成一条汇总", () => {
    const notes = planNotes([fired(1), fired(2), fired(3), fired(4), fired(5)], "BTC", 3);
    expect(notes).toHaveLength(4);
    expect(notes[3]).toEqual({ title: "到价提醒", body: "另有 2 条也到价了，回到页面查看", tag: "price-alert:more" });
  });
});
