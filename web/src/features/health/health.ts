import type { HealthFactors } from "../../config.ts";
import type { CoreBlock, CoreEnvelope, DataHealth, SqueezeEnvelope } from "../../contract/index.ts";
import { fmtAge } from "../../lib/format.ts";

export type AgeLevel = "fresh" | "delayed" | "stale";

/** 块年龄 > delayedFactor×cadence 为延迟，> staleFactor×cadence 为过期。 */
export function ageLevel(
  generatedMs: number,
  cadenceS: number,
  nowMs: number,
  factors: HealthFactors,
): AgeLevel {
  const ageMs = nowMs - generatedMs;
  const cadenceMs = cadenceS * 1000;
  if (ageMs > factors.staleFactor * cadenceMs) return "stale";
  if (ageMs > factors.delayedFactor * cadenceMs) return "delayed";
  return "fresh";
}

export function failingSources(core: CoreBlock): readonly DataHealth[] {
  return core.data_health.filter((source) => !source.ok);
}

export type AlertLevel = "info" | "warn" | "danger";

export interface HealthAlert {
  readonly id: string;
  readonly kind: "age" | "source" | "notice" | "refresh" | "missing";
  readonly level: AlertLevel;
  readonly title: string;
  readonly detail: string;
}

export interface HealthInput {
  readonly squeeze: SqueezeEnvelope | null;
  readonly core: CoreEnvelope | null;
  readonly nowMs: number;
  /**
   * 刚回到页面、旧数据还在对账的块：数据源与公告照常显示，但先不判断它的年龄
   * （变旧是因为页面之前没在拉，不是服务端停更）。
   */
  readonly settling?: { readonly squeeze: boolean; readonly core: boolean };
  /** 各块最后一次被确认的时刻（见 confirmedMsOf）；没给就按信封的生成时刻。 */
  readonly confirmedMs?: { readonly squeeze: number | null; readonly core: number | null };
}

const BLOCK_LABEL = { squeeze: "妖币雷达", core: "系统状态" } as const;
const LEVEL_RANK: Readonly<Record<AlertLevel, number>> = { danger: 0, warn: 1, info: 2 };

function ageAlert(
  envelope: SqueezeEnvelope | CoreEnvelope,
  confirmedMs: number,
  label: string,
  nowMs: number,
  factors: HealthFactors,
): HealthAlert | null {
  const level = ageLevel(confirmedMs, envelope.cadence_s, nowMs, factors);
  if (level === "fresh") return null;
  const stale = level === "stale";
  const every = Math.round(envelope.cadence_s / 60);
  return {
    id: `age:${envelope.block}`,
    kind: "age",
    level: stale ? "danger" : "warn",
    title: `${label} · ${stale ? "数据过期" : "数据延迟"}`,
    detail: `最后更新于 ${fmtAge(nowMs - confirmedMs)}（正常每 ${every} 分钟更新一次）${
      stale ? "，当前数值可能已失真，请勿据此判断。" : "。"
    }`,
  };
}

/** atMs：「上次成功 X 前」从哪一刻往回算。 */
export function describeSource(source: DataHealth, atMs: number): string {
  const error = source.error ?? "无错误信息";
  const lastOk =
    source.last_ok_ms === null ? "从未成功" : `上次成功 ${fmtAge(atMs - source.last_ok_ms)}`;
  return `${source.source}：${error}（${lastOk}）`;
}

/** 时长从系统状态块的生成时刻往回算，不用页面时钟（理由同 terminalAlerts.ts 的 sourceAlert）。 */
function sourceAlert(core: CoreEnvelope): HealthAlert | null {
  const failing = failingSources(core.payload);
  if (failing.length === 0) return null;
  return {
    id: "source",
    kind: "source",
    level: "warn",
    title: `数据源异常（${failing.length}/${core.payload.data_health.length}）`,
    detail: failing.map((source) => describeSource(source, core.generated_ms)).join("；"),
  };
}

/** 最严重的排最前，同级保持传入顺序。 */
export function sortAlerts(alerts: readonly HealthAlert[]): readonly HealthAlert[] {
  return alerts
    .map((alert, index) => ({ alert, index }))
    .sort((a, b) => LEVEL_RANK[a.alert.level] - LEVEL_RANK[b.alert.level] || a.index - b.index)
    .map(({ alert }) => alert);
}

/** 汇总妖币页顶部告警条要显示的内容，最严重的排最前。 */
export function buildHealthAlerts(input: HealthInput, factors: HealthFactors): readonly HealthAlert[] {
  const { squeeze, core, nowMs, settling } = input;
  const notices: readonly HealthAlert[] = (core?.payload.notices ?? []).map((text, index) => ({
    id: `notice:${index}`,
    kind: "notice",
    level: "info",
    title: "公告",
    detail: text,
  }));
  const ageOf = (envelope: SqueezeEnvelope | CoreEnvelope | null, id: "squeeze" | "core"): HealthAlert | null => {
    if (envelope === null || settling?.[id] === true) return null;
    return ageAlert(envelope, input.confirmedMs?.[id] ?? envelope.generated_ms, BLOCK_LABEL[id], nowMs, factors);
  };
  const alerts: readonly (HealthAlert | null)[] = [
    ageOf(squeeze, "squeeze"),
    ageOf(core, "core"),
    core ? sourceAlert(core) : null,
    ...notices,
  ];
  return sortAlerts(alerts.filter((alert): alert is HealthAlert => alert !== null));
}
