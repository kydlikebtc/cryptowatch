/**
 * 开发用假中继里 P4 的部分：两个新块的名字、既有块改用哪份夹具，以及评分块的时刻平移规则。
 * 只在本机开发与截图自查时使用。
 */

/** 疑似拐点与宏观数据的可用态单独存放；缺省夹具是「还没接入」的样子。 */
const AVAILABLE_STATE: ReadonlySet<string> = new Set(["pivots", "macro"]);

/** 一个块的夹具文件，相对于契约夹具目录。 */
export function fixtureFile(name: string): string {
  return `${AVAILABLE_STATE.has(name) ? "p4/" : ""}${name}.envelope.json`;
}

const HOUR_MS = 3_600_000;
/** 正式评分只在 UTC 0 / 4 / 8 / 12 / 16 / 20 点产生。 */
const FORMAL_MS = 4 * HOUR_MS;

type Row = Readonly<Record<string, unknown>>;

interface ScorePayload extends Row {
  readonly as_of_ms: number;
  readonly preview: (Row & { readonly as_of_ms: number }) | null;
  readonly history: readonly (Row & { readonly ts_ms: number })[];
  readonly replayed: readonly (Row & { readonly ts_ms: number })[];
  readonly shadow_track: (Row & { readonly since_ms: number }) | null;
  readonly factors: readonly (Row & { readonly as_of_ms: number | null })[];
  readonly disclosure: Row & { readonly live_since_ms: number };
}

function floorTo(value: number, step: number): number {
  return Math.floor(value / step) * step;
}

/**
 * 把评分块平移 deltaMs：正式值落在当时最近的 4 小时格上，小时预览落在整点（正好是正式格时没有预览）。
 * 回测定权的训练区间与长历史检验的起止是绝对日期，不动。返回新结构。
 */
export function shiftScore(payload: unknown, deltaMs: number): unknown {
  const score = payload as ScorePayload;
  const hour = (score.preview?.as_of_ms ?? score.as_of_ms) + floorTo(deltaMs, HOUR_MS);
  const formal = floorTo(hour, FORMAL_MS);
  const step = formal - score.as_of_ms;
  return {
    ...score,
    as_of_ms: formal,
    preview: score.preview === null || hour === formal ? null : { ...score.preview, as_of_ms: hour },
    history: score.history.map((point) => ({ ...point, ts_ms: point.ts_ms + step })),
    replayed: score.replayed.map((point) => ({ ...point, ts_ms: point.ts_ms + step })),
    shadow_track:
      score.shadow_track === null ? null : { ...score.shadow_track, since_ms: score.shadow_track.since_ms + step },
    factors: score.factors.map((row) => ({ ...row, as_of_ms: row.as_of_ms === null ? null : row.as_of_ms + step })),
    disclosure: { ...score.disclosure, live_since_ms: score.disclosure.live_since_ms + step },
  };
}
