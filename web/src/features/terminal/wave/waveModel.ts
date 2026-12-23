import { PHASE_CODES } from "../../../contract/index.ts";
import type { Booster, PhaseCode, PhaseDuration, WavePhase, WaveRange, WaveSegment } from "../../../contract/index.ts";
import { DASH } from "../../../lib/format.ts";
import { distPct, fmtSigned } from "../../../lib/formatMarket.ts";
import { fmtBoxHours } from "../range/rangeModel.ts";

/**
 * 波段状态卡的取数：全部是纯函数。阶段怎么判定在服务端的结构规则里，
 * 这里只把契约里的字段整理成要画的东西。
 */

/** 六个阶段的名字，与服务端规则文件里的 label 一致；当前阶段的名字以块里的 phase_label 为准。 */
export const PHASE_LABEL: Readonly<Record<PhaseCode, string>> = {
  forming: "箱体形成中",
  mature: "箱体成熟",
  breakout: "破位确认",
  expansion: "流畅延伸",
  target: "目标达成 / 窗口结束",
  failed: "破位失败",
};

export interface PhaseLamp {
  readonly code: PhaseCode;
  /** 阶段序号 1–6。 */
  readonly no: number;
  readonly label: string;
  readonly current: boolean;
}

/**
 * 六盏阶段灯。只点亮当前阶段：阶段之间不是严格的先后顺序（破位失败是分支），
 * 页面不去推断「已经走过哪些」。等待新箱体（null 阶段）时一盏都不亮。
 */
export function phaseLamps(wave: WavePhase): readonly PhaseLamp[] {
  return PHASE_CODES.map((code, index) => {
    const current = wave.phase_code === code;
    return { code, no: index + 1, label: current ? wave.phase_label : PHASE_LABEL[code], current };
  });
}

/** 「本阶段已持续多久」对比同阶段历史中位数。 */
export function phaseDurationText(duration: PhaseDuration): string | null {
  if (duration.cur_h === null) return null;
  const current = `本阶段已 ${fmtBoxHours(duration.cur_h)}`;
  if (duration.median_h === null || duration.n === 0) return `${current} · 同阶段还没有历史样本`;
  return `${current} · 同阶段历史中位 ${fmtBoxHours(duration.median_h)}（${duration.n} 段）`;
}

export interface WaveLevel {
  readonly key: keyof WaveRange;
  readonly label: string;
  readonly price: number;
  readonly distPct: number | null;
}

/** 波段所依据的 4H 箱体的五个价位，自上而下。 */
export function waveLevels(range: WaveRange, price: number | null): readonly WaveLevel[] {
  const rows = [
    { key: "brk_up_px", label: "上破确认位", price: range.brk_up_px },
    { key: "hi", label: "上沿", price: range.hi },
    { key: "mid", label: "中轴", price: range.mid },
    { key: "lo", label: "下沿", price: range.lo },
    { key: "brk_dn_px", label: "下破确认位", price: range.brk_dn_px },
  ] as const;
  return rows.map((row) => ({ ...row, distPct: distPct(row.price, price) }));
}

/** 助推因子的读数：z 值 / 分位 / 倍数 / 百分点，按因子各自的口径写；不可用时没有读数。 */
export function boosterValue(booster: Booster): string {
  const { value } = booster;
  if (!booster.available || value === null) return DASH;
  if (booster.id === "O_dvol_pct") return `${value.toFixed(0)} 分位`;
  if (booster.id === "V_mkt24h") return `${value.toFixed(2)} × 均值`;
  if (booster.id === "F_spot_perp24") return `Δz ${fmtSigned(value, 2)}`;
  if (booster.id === "E_btc_qqq") return `${fmtSigned(value, 1)} 个百分点`;
  return `z ${fmtSigned(value, 2)}`;
}

/** 波段历程：契约里按开始时间升序，页面上最近结束的排最前。 */
export function historyLatestFirst(history: readonly WaveSegment[]): readonly WaveSegment[] {
  return [...history].sort((a, b) => b.start_ms - a.start_ms);
}
