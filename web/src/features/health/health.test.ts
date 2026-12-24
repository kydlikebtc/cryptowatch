import { describe, expect, it } from "vitest";

import { coreFixture, squeezeFixture } from "../../test/fixtures.ts";
import { ageLevel, buildHealthAlerts, failingSources } from "./health.ts";

const FACTORS = { delayedFactor: 1.5, staleFactor: 3 };
const T0 = 1_797_674_400_000;

describe("ageLevel", () => {
  it.each([
    [0, "fresh"],
    [900, "fresh"],
    [901, "delayed"],
    [1800, "delayed"],
    [1801, "stale"],
    [-30, "fresh"],
  ] as const)("cadence 600s、年龄 %ss → %s", (ageS, expected) => {
    expect(ageLevel(T0, 600, T0 + ageS * 1000, FACTORS)).toBe(expected);
  });
});

describe("failingSources", () => {
  it("只挑出 ok=false 的数据源", () => {
    expect(failingSources(coreFixture().payload).map((s) => s.source)).toEqual(["okx.rubik"]);
  });
});

describe("buildHealthAlerts", () => {
  const squeeze = squeezeFixture();
  const core = coreFixture();

  it("数据新鲜且全部数据源正常时只有公告", () => {
    const healthy = {
      ...core,
      payload: { ...core.payload, data_health: core.payload.data_health.filter((s) => s.ok) },
    };
    const alerts = buildHealthAlerts({ squeeze, core: healthy, nowMs: T0 + 60_000 }, FACTORS);
    expect(alerts.map((a) => a.kind)).toEqual(["notice"]);
    expect(alerts[0]!.level).toBe("info");
  });

  it("数据源异常时给出告警，带错误与上次成功时间", () => {
    const alerts = buildHealthAlerts({ squeeze, core, nowMs: T0 + 60_000 }, FACTORS);
    const source = alerts.find((a) => a.kind === "source");
    expect(source).toBeDefined();
    expect(source!.level).toBe("warn");
    expect(source!.title).toContain("数据源异常");
    expect(source!.detail).toContain("okx.rubik");
    expect(source!.detail).toContain("HTTP 429");
    expect(source!.detail).toContain("上次成功 25 分钟前");
  });

  it("「上次成功」按系统状态块的生成时刻算：回放抽稀过的快照，5 秒前的失败不说成 50 分钟前", () => {
    const failed = { source: "okx.rest", ok: false, last_ok_ms: T0 - 5_000, latency_ms: null, error: "连接超时" };
    const thinned = { ...core, payload: { ...core.payload, data_health: [failed] } };
    const nowMs = T0 + 50 * 60_000;
    const confirmedMs = { squeeze: nowMs - 30_000, core: nowMs - 30_000 };
    const alerts = buildHealthAlerts({ squeeze, core: thinned, nowMs, confirmedMs }, FACTORS);
    expect(alerts.find((a) => a.kind === "source")!.detail).toBe("okx.rest：连接超时（上次成功 刚刚）");
  });

  it("超过 1.5 倍 cadence 显示数据延迟", () => {
    const alerts = buildHealthAlerts({ squeeze, core, nowMs: T0 + 1000 * 1000 }, FACTORS);
    const age = alerts.filter((a) => a.kind === "age");
    expect(age).toHaveLength(2);
    expect(age[0]!.title).toBe("妖币雷达 · 数据延迟");
    expect(age[0]!.level).toBe("warn");
    expect(age[0]!.detail).toContain("16 分钟前");
  });

  it("超过 3 倍 cadence 显示数据过期，且排在最前", () => {
    const alerts = buildHealthAlerts({ squeeze, core, nowMs: T0 + 2000 * 1000 }, FACTORS);
    expect(alerts[0]!.title).toBe("妖币雷达 · 数据过期");
    expect(alerts[0]!.level).toBe("danger");
  });

  it("内容早、但最近还确认过（历史回放）：按确认时刻算，不报延迟", () => {
    const nowMs = T0 + 2000 * 1000;
    const input = { squeeze, core, nowMs, confirmedMs: { squeeze: nowMs - 1000, core: nowMs - 1000 * 1000 } };
    const age = buildHealthAlerts(input, FACTORS).filter((a) => a.kind === "age");
    expect(age.map((a) => a.title)).toEqual(["系统状态 · 数据延迟"]);
    expect(age[0]!.detail).toContain("16 分钟前");
  });

  it("块尚未加载时不报年龄告警", () => {
    expect(buildHealthAlerts({ squeeze: null, core: null, nowMs: T0 }, FACTORS)).toEqual([]);
  });
});
