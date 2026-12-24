import { describe, expect, it } from "vitest";

import { DEFAULT_FILTER, FeedFilterSchema, clearHidden, hiddenText, toggleCat } from "./sentinelFilter.ts";

describe("哨兵列表筛选", () => {
  it("点一下隐藏该类别，再点恢复；不改原来的对象", () => {
    const once = toggleCat(DEFAULT_FILTER, "market");
    expect(once.offCats).toEqual(["market"]);
    expect(toggleCat(once, "market").offCats).toEqual([]);
    expect(DEFAULT_FILTER.offCats).toEqual([]);
  });

  it("藏了东西就说明藏了什么；什么都没藏为 null", () => {
    expect(hiddenText(DEFAULT_FILTER)).toBeNull();
    expect(hiddenText({ ...DEFAULT_FILTER, view: "important" })).toBeNull();
    expect(hiddenText({ ...DEFAULT_FILTER, offCats: ["market", "system"] })).toBe("已隐藏 2 类");
    expect(hiddenText({ ...DEFAULT_FILTER, dir: "down" })).toBe("只看偏空");
    expect(hiddenText({ ...DEFAULT_FILTER, offCats: ["market"], dir: "none" })).toBe("已隐藏 1 类，只看无方向");
  });

  it("全部显示：类别与方向都放开，看哪个列表不变", () => {
    expect(clearHidden({ view: "important", offCats: ["market"], dir: "up" })).toEqual({
      ...DEFAULT_FILTER,
      view: "important",
    });
  });

  it("存下来的内容看不懂就不认（由调用方退回默认）", () => {
    expect(FeedFilterSchema.safeParse(DEFAULT_FILTER).success).toBe(true);
    expect(FeedFilterSchema.safeParse({ ...DEFAULT_FILTER, offCats: ["没有这一类"] }).success).toBe(false);
    expect(FeedFilterSchema.safeParse({ ...DEFAULT_FILTER, dir: "sideways" }).success).toBe(false);
    expect(FeedFilterSchema.safeParse({ offCats: [] }).success).toBe(false);
  });
});
