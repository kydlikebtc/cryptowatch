import type { LadderItem } from "../../../contract/index.ts";

/**
 * 价格梯度图的选桶与排布：全部是纯函数，输入契约里的条目与现价，输出要画的行。
 * 组件只负责把结果画出来。
 */

export interface LadderConfig {
  /** 可选步长（美元），从细到粗。 */
  readonly steps: readonly number[];
  /** 价格跨度 ÷ 步长 不超过这么多档时选用该步长。 */
  readonly maxSpanRows: number;
  /** 每桶每侧最多显示几条。 */
  readonly perSideMax: number;
}

export interface LadderInput {
  readonly upcoming: readonly LadderItem[];
  readonly past: readonly LadderItem[];
  /** 现价（优先用实时价）；没有时不画现价行。 */
  readonly price: number | null;
  /** 服务端聚合条目用的桶宽，页面步长不会比它细。 */
  readonly bucketUsd: number;
  /** 打开的类别 id；不传表示全部打开。 */
  readonly enabled?: ReadonlySet<string>;
  /** 只排现价 ±viewPct% 内的条目；null / 不传表示显示全部。没有现价时无从截断。 */
  readonly viewPct?: number | null;
}

/**
 * 条目加上稳定的 id，渲染与悬停 / 固定状态用它做键。id 取自条目自身（哪一侧、类别、名称、价位、
 * 时刻），不用数组下标：块每分钟刷新，前面多一条或少一条时下标会错位，固定着的明细就会悄悄
 * 换成另一条条目的内容。条目从块里消失后 id 也随之消失，明细自然关闭。
 */
export interface LadderEntry {
  readonly id: string;
  readonly item: LadderItem;
}

export interface LadderCell {
  readonly shown: readonly LadderEntry[];
  /** 因每桶上限被折叠掉的条数。 */
  readonly hidden: number;
}

/** above / below 相对现价；没有现价时都是 all。 */
export type LadderZone = "above" | "below" | "all";

export interface LadderBucketRow {
  readonly kind: "bucket";
  readonly key: string;
  readonly zone: LadderZone;
  /** 桶的价格范围 [lo, hi)。 */
  readonly lo: number;
  readonly hi: number;
  readonly mid: number;
  /** 桶中间价距现价的百分比；现价就在桶内时为 0，没有现价时为 null。 */
  readonly distPct: number | null;
  readonly containsPrice: boolean;
  readonly upcoming: LadderCell;
  readonly past: LadderCell;
}

export interface LadderPriceRow {
  readonly kind: "price";
  readonly key: "price";
  readonly price: number;
}

export interface LadderGapRow {
  readonly kind: "gap";
  readonly key: string;
  /** 跳过了多少个空档。 */
  readonly skipped: number;
}

export type LadderRow = LadderBucketRow | LadderPriceRow | LadderGapRow;

export interface LadderLayout {
  readonly step: number;
  readonly rows: readonly LadderRow[];
  /** 参与排布的条目总数（类别开关与视野截断之后）。 */
  readonly total: number;
  /** 类别开着、但落在视野（现价 ±viewPct%）之外而没排出来的条目数。 */
  readonly clipped: number;
  /** 被每桶上限折叠掉的条目总数。 */
  readonly hidden: number;
}

/** 步长自适应：在不细于 bucketUsd 的候选里，取「跨度装得下」的最细一档；都装不下用最粗的。 */
export function pickStep(prices: readonly number[], bucketUsd: number, config: LadderConfig): number {
  const candidates = config.steps.filter((step) => step >= bucketUsd);
  const coarsest = candidates.at(-1);
  if (coarsest === undefined) return bucketUsd;
  if (prices.length === 0) return candidates[0] ?? coarsest;
  const span = Math.max(...prices) - Math.min(...prices);
  return candidates.find((step) => span / step <= config.maxSpanRows) ?? coarsest;
}

function byPriorityDesc(a: LadderEntry, b: LadderEntry): number {
  return b.item.priority - a.item.priority;
}

/**
 * 一个桶、一侧里选出要显示的条目：先让每个类别出一条优先级最高的，
 * 再按优先级补齐到 max；类别数超过 max 时保留优先级最高的那些类别。
 */
export function selectForBucket(entries: readonly LadderEntry[], max: number): LadderCell {
  // Array.prototype.sort 是稳定排序：同分保持传入顺序。
  const ranked = [...entries].sort(byPriorityDesc);
  const seen = new Set<string>();
  const heads: LadderEntry[] = [];
  const rest: LadderEntry[] = [];
  for (const entry of ranked) {
    if (seen.has(entry.item.cat)) {
      rest.push(entry);
    } else {
      seen.add(entry.item.cat);
      heads.push(entry);
    }
  }
  const kept = heads.slice(0, max);
  const chosen = new Set([...kept, ...rest.slice(0, Math.max(0, max - kept.length))]);
  // 按 ranked 的顺序输出，保底条目与补齐条目混排后仍是优先级降序、同分保持原顺序。
  const shown = ranked.filter((entry) => chosen.has(entry));
  return { shown, hidden: entries.length - shown.length };
}

/** 发生时间从近到远；没有时刻的排最后。稳定排序，同刻保持传入顺序。 */
function byTimeDesc(a: LadderEntry, b: LadderEntry): number {
  return (b.item.time_ms ?? Number.NEGATIVE_INFINITY) - (a.item.time_ms ?? Number.NEGATIVE_INFINITY);
}

/**
 * 「已发生」一侧的一个桶：保留哪些条目与「参考价位」一侧同一套规则（类别保底 + 优先级），
 * 但显示顺序按发生时间从近到远——已经发生的事，越近的越该先看到。
 */
export function arrangePast(entries: readonly LadderEntry[], max: number): LadderCell {
  const cell = selectForBucket(entries, max);
  return { shown: [...cell.shown].sort(byTimeDesc), hidden: cell.hidden };
}

/** 价位是否落在现价 ±viewPct% 之内（含边界）；缺现价或不设视野时一律算在内。 */
export function withinView(itemPrice: number, price: number | null, viewPct: number | null | undefined): boolean {
  if (price === null || viewPct === null || viewPct === undefined) return true;
  // 两边都乘开再比，避免先做除法带来的浮点误差把正好落在边界上的价位挤出去。
  return Math.abs(itemPrice - price) * 100 <= price * viewPct;
}

function entryKey(prefix: string, item: LadderItem): string {
  return [prefix, item.cat, item.label, item.price, item.time_ms ?? ""].join("|");
}

function toEntries(items: readonly LadderItem[], prefix: string, enabled?: ReadonlySet<string>): LadderEntry[] {
  const seen = new Map<string, number>();
  return items
    .map((item) => {
      const key = entryKey(prefix, item);
      const repeat = seen.get(key) ?? 0;
      seen.set(key, repeat + 1);
      // 内容完全相同的条目极少见，出现时按先后编号，保证键不重复。
      return { id: repeat === 0 ? key : `${key}#${repeat}`, item };
    })
    .filter((entry) => enabled === undefined || enabled.has(entry.item.cat));
}

function zoneOf(itemPrice: number, price: number | null): LadderZone {
  if (price === null) return "all";
  return itemPrice >= price ? "above" : "below";
}

interface Draft {
  readonly zone: LadderZone;
  readonly lo: number;
  readonly upcoming: LadderEntry[];
  readonly past: LadderEntry[];
}

function collect(
  entries: readonly LadderEntry[],
  side: "upcoming" | "past",
  step: number,
  price: number | null,
  drafts: Map<string, Draft>,
): void {
  for (const entry of entries) {
    const zone = zoneOf(entry.item.price, price);
    const lo = Math.floor(entry.item.price / step) * step;
    const key = `${zone}:${lo}`;
    const draft = drafts.get(key) ?? { zone, lo, upcoming: [], past: [] };
    draft[side].push(entry);
    drafts.set(key, draft);
  }
}

function toBucketRow(draft: Draft, step: number, price: number | null, max: number): LadderBucketRow {
  const hi = draft.lo + step;
  const mid = draft.lo + step / 2;
  const containsPrice = price !== null && price >= draft.lo && price < hi;
  const distPct = price === null ? null : containsPrice ? 0 : (mid / price - 1) * 100;
  return {
    kind: "bucket",
    key: `${draft.zone}:${draft.lo}`,
    zone: draft.zone,
    lo: draft.lo,
    hi,
    mid,
    distPct,
    containsPrice,
    upcoming: selectForBucket(draft.upcoming, max),
    past: arrangePast(draft.past, max),
  };
}

/** 同一区内相邻两桶之间如果隔着空档，插一条压缩行。 */
function withGaps(rows: readonly LadderBucketRow[], step: number): LadderRow[] {
  const out: LadderRow[] = [];
  rows.forEach((row, index) => {
    const previous = rows[index - 1];
    if (previous) {
      const skipped = Math.round((previous.lo - row.lo) / step) - 1;
      if (skipped > 0) out.push({ kind: "gap", key: `gap:${row.key}`, skipped });
    }
    out.push(row);
  });
  return out;
}

/** 现价行与紧邻它的桶之间隔着多少空档（现价自己所在的档不算）。 */
function gapToPrice(row: LadderBucketRow | undefined, price: number, step: number): number {
  if (!row) return 0;
  const priceLo = Math.floor(price / step) * step;
  return Math.max(0, Math.round(Math.abs(row.lo - priceLo) / step) - 1);
}

function assemble(buckets: readonly LadderBucketRow[], price: number | null, step: number): LadderRow[] {
  const sorted = [...buckets].sort((a, b) => b.lo - a.lo);
  if (price === null) return withGaps(sorted, step);
  const above = sorted.filter((row) => row.zone === "above");
  const below = sorted.filter((row) => row.zone === "below");
  const upGap = gapToPrice(above.at(-1), price, step);
  const downGap = gapToPrice(below[0], price, step);
  return [
    ...withGaps(above, step),
    ...(upGap > 0 ? [{ kind: "gap", key: "gap:price:up", skipped: upGap } as const] : []),
    { kind: "price", key: "price", price },
    ...(downGap > 0 ? [{ kind: "gap", key: "gap:price:down", skipped: downGap } as const] : []),
    ...withGaps(below, step),
  ];
}

/** 把梯度图条目排成要画的行：类别过滤 → 视野截断 → 选步长 → 分桶 → 每桶每侧限额 → 插入现价行与空档行。 */
export function buildLadder(input: LadderInput, config: LadderConfig): LadderLayout {
  // id 取自原数组里的位置，先编号再截断：现价移动导致条目进出视野时，别的条目的 id 不变。
  const inView = (entry: LadderEntry): boolean => withinView(entry.item.price, input.price, input.viewPct);
  const enabledUpcoming = toEntries(input.upcoming, "u", input.enabled);
  const enabledPast = toEntries(input.past, "p", input.enabled);
  const upcoming = enabledUpcoming.filter(inView);
  const past = enabledPast.filter(inView);
  const all = [...upcoming, ...past];
  const clipped = enabledUpcoming.length + enabledPast.length - all.length;
  if (all.length === 0) {
    return { step: pickStep([], input.bucketUsd, config), rows: [], total: 0, hidden: 0, clipped };
  }

  const prices = all.map((entry) => entry.item.price);
  const step = pickStep(input.price === null ? prices : [...prices, input.price], input.bucketUsd, config);
  const drafts = new Map<string, Draft>();
  collect(upcoming, "upcoming", step, input.price, drafts);
  collect(past, "past", step, input.price, drafts);
  const buckets = [...drafts.values()].map((draft) => toBucketRow(draft, step, input.price, config.perSideMax));
  const hidden = buckets.reduce((sum, row) => sum + row.upcoming.hidden + row.past.hidden, 0);
  return { step, rows: assemble(buckets, input.price, step), total: all.length, hidden, clipped };
}
