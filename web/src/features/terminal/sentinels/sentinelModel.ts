import { SEVERITIES } from "../../../contract/index.ts";
import type { SentinelCat, SentinelEvent, Severity } from "../../../contract/index.ts";

/**
 * 哨兵流的纯逻辑：筛选、新事件判定、高亮到期、提醒计划。
 * 不碰时钟、不碰浏览器接口——时间与状态都由调用方显式传入传出。
 */

export const SEVERITY_TEXT: Readonly<Record<Severity, string>> = { info: "提示", warn: "注意", alert: "告警" };

/** severity 是否不低于 min。 */
export function atLeast(severity: Severity, min: Severity): boolean {
  return SEVERITIES.indexOf(severity) >= SEVERITIES.indexOf(min);
}

export type DirFilter = "all" | "up" | "down" | "none";

export const DIR_FILTERS: readonly { readonly id: DirFilter; readonly label: string }[] = [
  { id: "all", label: "全部" },
  { id: "up", label: "偏多" },
  { id: "down", label: "偏空" },
  { id: "none", label: "无方向" },
];

const DIR_OF_FILTER: Readonly<Record<Exclude<DirFilter, "all">, SentinelEvent["dir"]>> = { up: 1, down: -1, none: 0 };

/** 按类别（关掉的不显示）与方向筛选；保持原顺序（最新在前）。 */
export function filterEvents(
  events: readonly SentinelEvent[],
  offCats: ReadonlySet<SentinelCat>,
  dir: DirFilter,
): readonly SentinelEvent[] {
  return events.filter((event) => !offCats.has(event.cat) && (dir === "all" || event.dir === DIR_OF_FILTER[dir]));
}

export interface TrackState {
  /** 见过的事件 id（新的在前）；还没收到过数据时为 null。 */
  readonly seen: ReadonlySet<string> | null;
  /** 正在高亮的事件 id → 高亮到什么时候（毫秒时间戳）。 */
  readonly freshUntil: ReadonlyMap<string, number>;
}

export const EMPTY_TRACK: TrackState = { seen: null, freshUntil: new Map() };

export interface TrackConfig {
  readonly highlightMs: number;
  readonly seenMax: number;
  /** 事件发生超过这么久才第一次见到的，不算新事件（只记为见过）。 */
  readonly freshMaxAgeMs: number;
}

export interface TrackStep {
  readonly state: TrackState;
  /** 这一轮新出现的事件（最新在前）。 */
  readonly fresh: readonly SentinelEvent[];
}

/**
 * 拿到一轮事件后推进状态。第一轮只建立基线：打开页面时已经在列表里的事件不算「新」，
 * 否则每次进页面都会高亮一屏、响一串。之后没见过的 id 里，只有发生时刻够近（不超过
 * freshMaxAgeMs）的才算新事件：服务重启补算、从零重建时块里会一次冒出一批历史事件，它们
 * 只记为见过，不高亮也不提醒（服务端同样不把它们推到外部渠道）。
 */
export function trackEvents(
  state: TrackState,
  events: readonly SentinelEvent[],
  nowMs: number,
  config: TrackConfig,
): TrackStep {
  if (state.seen === null) return { state: { ...state, seen: new Set(events.map((e) => e.id)) }, fresh: [] };
  const known = state.seen;
  const unseen = events.filter((event) => !known.has(event.id));
  if (unseen.length === 0) return { state, fresh: unseen };
  const fresh = unseen.filter((event) => nowMs - event.ts_ms <= config.freshMaxAgeMs);
  // 新的排前面再截断：块里最多 40 条，seenMax 远大于它，还在块里的事件不会被挤出去而被重复判新。
  const seen = new Set([...unseen.map((event) => event.id), ...known].slice(0, config.seenMax));
  const freshUntil = new Map(state.freshUntil);
  for (const event of fresh) freshUntil.set(event.id, nowMs + config.highlightMs);
  return { state: { seen, freshUntil }, fresh };
}

/** 去掉高亮已到期的事件；没有到期的就原样返回（同一个对象）。 */
export function expireFresh(state: TrackState, nowMs: number): TrackState {
  const alive = [...state.freshUntil].filter(([, until]) => until > nowMs);
  if (alive.length === state.freshUntil.size) return state;
  return { ...state, freshUntil: new Map(alive) };
}

/** 最早一个高亮什么时候到期；没有高亮为 null。 */
export function nextExpiry(state: TrackState): number | null {
  if (state.freshUntil.size === 0) return null;
  return Math.min(...state.freshUntil.values());
}

export interface NotificationPlan {
  readonly title: string;
  readonly body: string;
  /** 同一个 tag 的通知会互相替换，不会叠一摞。 */
  readonly tag: string;
}

/** 一条事件的通知内容。标题与正文都是纯文本。 */
export function notificationOf(event: SentinelEvent): NotificationPlan {
  const body = [...event.lines, ...(event.context === null ? [] : [event.context])].join("\n");
  return { title: `${SEVERITY_TEXT[event.severity]} · ${event.title}`, body, tag: `sentinel:${event.id}` };
}

export interface AlertOptions {
  readonly sound: boolean;
  readonly notify: boolean;
  /** 低于这个严重度的事件只高亮，不响也不弹。 */
  readonly minSeverity: Severity;
  /** 一轮最多弹几条通知，多出来的合成一条汇总。 */
  readonly maxNotifications: number;
}

export interface AlertPlan {
  readonly sound: boolean;
  readonly notifications: readonly NotificationPlan[];
}

/** 一轮新事件该怎么提醒：响不响、弹哪些通知。 */
export function planAlerts(fresh: readonly SentinelEvent[], options: AlertOptions): AlertPlan {
  const worthy = fresh.filter((event) => atLeast(event.severity, options.minSeverity));
  if (worthy.length === 0) return { sound: false, notifications: [] };
  if (!options.notify) return { sound: options.sound, notifications: [] };
  const shown = worthy.slice(0, options.maxNotifications).map(notificationOf);
  const rest = worthy.length - shown.length;
  const more: readonly NotificationPlan[] =
    rest > 0 ? [{ title: "哨兵", body: `另有 ${rest} 条新事件，回到终端页查看`, tag: "sentinel:more" }] : [];
  return { sound: options.sound, notifications: [...shown, ...more] };
}
