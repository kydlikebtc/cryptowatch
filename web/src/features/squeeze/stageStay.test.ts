import { describe, expect, it } from "vitest";

import { fmtStay, stageStay } from "./stageStay.ts";

const MIN = 60_000;
const HOUR = 60 * MIN;
const AT = 1_797_674_400_000;

describe("fmtStay：在当前阶段停留多久", () => {
  it.each([
    [0, "刚进入"],
    [20_000, "刚进入"],
    [10 * MIN, "已 10 分钟"],
    [59 * MIN, "已 59 分钟"],
    [90 * MIN, "已 1 小时"],
    [47 * HOUR, "已 47 小时"],
    [48 * HOUR, "已 2 天"],
    [67 * HOUR, "已 2 天"],
  ])("%d 毫秒 → %s", (ms, text) => {
    expect(fmtStay(ms)).toBe(text);
  });

  it("差几秒到整点的按整点算：行情时刻总比进入时刻早几秒取", () => {
    expect(fmtStay(27 * HOUR - 1_800)).toBe("已 27 小时");
  });

  it("时刻倒挂（同一轮里先取的行情）当作刚进入", () => {
    expect(fmtStay(-1_800)).toBe("刚进入");
  });
});

describe("stageStay：只算到最后一次看到它的时刻", () => {
  it("用候选行自己的更新时刻，不用现在：停更之后不会越算越长", () => {
    expect(stageStay({ stage_entered_ms: AT - 3 * HOUR, updated_ms: AT })).toBe("已 3 小时");
  });

  it("旧快照或没有记录：不知道就不写", () => {
    expect(stageStay({ stage_entered_ms: null, updated_ms: AT })).toBeNull();
  });
});
