import { describe, expect, it } from "vitest";

import { fmtBeijing, localTimeNote } from "./replayTime.ts";

/** 2026-12-18 14:35（北京时间）。 */
const AT = Date.UTC(2026, 11, 18, 6, 35);

describe("回放横幅里的时刻", () => {
  it("一律写北京时间", () => {
    expect(fmtBeijing(AT)).toBe("2026-12-18 14:35");
  });

  it("本机不在北京时间：说明卡片内的时刻按本机时区，并给出对应的本机时刻", () => {
    expect(localTimeNote(AT, "America/New_York")).toBe("卡片内的时刻按本机时区显示，此刻是本机的 2026-12-18 01:35");
    expect(localTimeNote(AT, "Asia/Tokyo")).toBe("卡片内的时刻按本机时区显示，此刻是本机的 2026-12-18 15:35");
  });

  it("本机就是北京时间（或同一时差）：不用多说", () => {
    expect(localTimeNote(AT, "Asia/Shanghai")).toBeNull();
    expect(localTimeNote(AT, "Asia/Singapore")).toBeNull();
  });
});
