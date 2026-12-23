/** 坐标换算与刻度（纯函数）。坐标系与画布一致：原点左上、y 向下，单位 CSS 像素。 */

export interface Span {
  readonly lo: number;
  readonly hi: number;
}

export interface Rect {
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
}

export function clamp(value: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, value));
}

export function contains(rect: Rect, x: number, y: number): boolean {
  return x >= rect.x && x < rect.x + rect.width && y >= rect.y && y < rect.y + rect.height;
}

function ratio(value: number, span: Span): number {
  const width = span.hi - span.lo;
  return width === 0 ? 0.5 : (value - span.lo) / width;
}

/** 价格 → y：价格越高越靠上。 */
export function priceToY(price: number, domain: Span, rect: Rect): number {
  return rect.y + rect.height * (1 - ratio(price, domain));
}

export function yToPrice(y: number, domain: Span, rect: Rect): number {
  if (rect.height === 0) return domain.lo;
  return domain.lo + (domain.hi - domain.lo) * (1 - (y - rect.y) / rect.height);
}

/** 列（可为小数，列 i 覆盖 [i, i+1)）→ x。 */
export function colToX(col: number, window: Span, rect: Rect): number {
  return rect.x + rect.width * ratio(col, window);
}

export function xToCol(x: number, window: Span, rect: Rect): number {
  if (rect.width === 0) return window.lo;
  return window.lo + ((x - rect.x) / rect.width) * (window.hi - window.lo);
}

const NICE = [1, 2, 2.5, 5, 10] as const;

/** 不小于 raw 的「整」步长：1 / 2 / 2.5 / 5 × 10 的幂。 */
export function niceStep(raw: number): number {
  if (!Number.isFinite(raw) || raw <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  const picked = NICE.find((candidate) => unit <= candidate + 1e-9) ?? 10;
  return picked * power;
}

/** 价格轴刻度：相邻至少相隔 minGapPx。 */
export function priceTicks(domain: Span, heightPx: number, minGapPx: number): readonly number[] {
  const span = domain.hi - domain.lo;
  if (span <= 0 || heightPx <= 0) return [];
  const step = niceStep((span / heightPx) * minGapPx);
  const first = Math.ceil(domain.lo / step);
  const last = Math.floor(domain.hi / step);
  return Array.from({ length: Math.max(0, last - first + 1) }, (_, index) => (first + index) * step);
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const TIME_STEPS = [
  MINUTE,
  2 * MINUTE,
  5 * MINUTE,
  10 * MINUTE,
  15 * MINUTE,
  30 * MINUTE,
  HOUR,
  2 * HOUR,
  4 * HOUR,
  6 * HOUR,
  12 * HOUR,
  DAY,
] as const;

export interface TimeTick {
  readonly ms: number;
  /** 当地零点：标日期而不是时刻。 */
  readonly day: boolean;
}

/**
 * 时间轴刻度：落在当地整点上，相邻至少相隔 minGapPx。
 * tzOffsetMin 与 `Date.getTimezoneOffset()` 同号（东八区为 −480），由调用方传入。
 */
export function timeTicks(range: Span, widthPx: number, minGapPx: number, tzOffsetMin: number): readonly TimeTick[] {
  const span = range.hi - range.lo;
  if (span <= 0 || widthPx <= 0) return [];
  const raw = (span / widthPx) * minGapPx;
  const step = TIME_STEPS.find((candidate) => candidate >= raw) ?? Math.ceil(raw / DAY) * DAY;
  const offset = tzOffsetMin * MINUTE;
  const first = Math.ceil((range.lo - offset) / step);
  const last = Math.floor((range.hi - offset) / step);
  return Array.from({ length: Math.max(0, last - first + 1) }, (_, index) => {
    const local = (first + index) * step;
    return { ms: local + offset, day: local % DAY === 0 };
  });
}

/** 有限个数的线性插值分位（q 取 0–1）；空数组为 null。 */
export function quantile(values: readonly number[], q: number): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const at = clamp(q, 0, 1) * (sorted.length - 1);
  const low = sorted[Math.floor(at)] ?? 0;
  const high = sorted[Math.ceil(at)] ?? low;
  return low + (high - low) * (at - Math.floor(at));
}
