import type { Exchange, SqueezeBlock, StageCode } from "../../contract/index.ts";
import { currentSym } from "../squeeze/renamedSyms.ts";

/**
 * 从妖币快照里认出「标的进入了某个阶段」。全部是纯函数。
 *
 * 口径跟着服务端走，不在前端比较两份快照猜：
 * - 信号清单（signals）记的是进入「观察」以外的阶段，同一标的同一阶段在冷却期内不重复记；
 *   旧规则（repeat_in_stage）停在同一阶段里过了冷却期也会再记一条，来源阶段为 null，那不是进入；
 * - 候选里的 stage_entered_ms 是进入当前阶段的时刻；为 null 是服务端说不清（首轮、断档、缺输入），不算。
 */

export interface StageEntry {
  /** 同一次进入在两处、在几个标签页里都是同一个 id。 */
  readonly id: string;
  readonly exchange: Exchange;
  readonly sym: string;
  readonly stage: StageCode;
  /** 从哪个阶段来；不知道为 null。 */
  readonly prevStage: StageCode | null;
  /** 发现这次变化的那一轮扫描的开始时刻。 */
  readonly enteredMs: number;
  readonly score: number;
  readonly price: number;
  /** 在信号清单里。 */
  readonly signal: boolean;
}

type EntrySource = Pick<SqueezeBlock, "signals" | "candidates" | "rules">;

/** 代号按现名算：服务升级前后，同一次进入从 RAYSOL 变成 RAY，不能当成新的再报一遍。 */
const idOf = (exchange: Exchange, sym: string, stage: StageCode, ms: number): string =>
  `${exchange}:${currentSym(sym)}:${stage}:${ms}`;

/** 信号清单里真正算「进入」的。旧规则下来源为 null 分不清是重复还是进入，要候选的进入时刻对得上才算。 */
function enteredSignals({ signals, candidates, rules }: EntrySource): SqueezeBlock["signals"] {
  if (!rules.signals.repeat_in_stage) return signals;
  const confirmed = new Set(
    candidates.flatMap((row) =>
      row.stage_entered_ms === null ? [] : [idOf(row.exchange, row.sym, row.stage_code, row.stage_entered_ms)],
    ),
  );
  return signals.filter(
    (row) => row.prev_stage_code !== null || confirmed.has(idOf(row.exchange, row.sym, row.stage_code, row.triggered_ms)),
  );
}

export function entriesOf(source: EntrySource): readonly StageEntry[] {
  const recorded = enteredSignals(source).map((row): StageEntry => ({
    id: idOf(row.exchange, row.sym, row.stage_code, row.triggered_ms),
    exchange: row.exchange,
    sym: currentSym(row.sym),
    stage: row.stage_code,
    prevStage: row.prev_stage_code,
    enteredMs: row.triggered_ms,
    score: row.score,
    price: row.price,
    signal: true,
  }));
  const known = new Set(recorded.map((entry) => entry.id));
  const current = source.candidates.flatMap((row): readonly StageEntry[] => {
    if (row.stage_entered_ms === null) return [];
    const id = idOf(row.exchange, row.sym, row.stage_code, row.stage_entered_ms);
    if (known.has(id)) return [];
    const { exchange, stage_code: stage, stage_entered_ms: enteredMs, squeeze_score: score, price } = row;
    return [{ id, exchange, sym: currentSym(row.sym), stage, prevStage: null, enteredMs, score, price, signal: false }];
  });
  return [...recorded, ...current];
}

export interface EntryTrack {
  readonly seen: ReadonlySet<string>;
  /** 从哪一轮之后算起：没见过、但不晚于它的，是服务端补进来的历史。 */
  readonly sinceMs: number;
  /** 上一份数据是哪一轮的。 */
  readonly runMs: number;
}

export interface TrackStep {
  readonly track: EntryTrack;
  readonly fresh: readonly StageEntry[];
  /** 这份数据比上一份旧。 */
  readonly regressed: boolean;
}

/**
 * 用一份新数据推进「见过哪些」。第一份（track 为 null）只当基线。
 *
 * 快照倒退（中继换了旧数据，或服务端时钟调回来）时什么都不报，只把里面的记为见过，并把起点跟着调回去：
 * 旧数据回到新数据时，见过的不会重报；时钟快过一阵再改回来时，之后的变化也不会被当成历史。
 */
export function trackEntries(
  track: EntryTrack | null,
  block: EntrySource & Pick<SqueezeBlock, "run">,
  { seenMax }: { readonly seenMax: number },
): TrackStep {
  const runMs = block.run.started_ms;
  const entries = entriesOf(block);
  const regressed = track !== null && runMs < track.runMs;
  const sinceMs = track === null ? runMs : regressed ? Math.min(track.sinceMs, runMs) : track.sinceMs;
  const before = track?.seen ?? new Set<string>();
  const fresh =
    track === null || regressed ? [] : entries.filter((entry) => entry.enteredMs > sinceMs && !before.has(entry.id));
  // 这一份里的排在最后：超过上限时先忘掉久没出现的。
  const now = new Set(entries.map((entry) => entry.id));
  const seen = new Set([...[...before].filter((id) => !now.has(id)), ...now].slice(-seenMax));
  return { track: { seen, sinceMs, runMs }, fresh, regressed };
}

export interface EntryFilter {
  readonly stages: readonly StageCode[];
  /** 关注的标的代号，两所都算。 */
  readonly watch: readonly string[];
}

/** 按设置挑出要提醒的；关注的在前，其余按评分从高到低。 */
export function pickEntries(fresh: readonly StageEntry[], { stages, watch }: EntryFilter): readonly StageEntry[] {
  const watched = (entry: StageEntry): boolean => watch.includes(entry.sym);
  const picked = fresh.filter((entry) => watched(entry) || (entry.signal && stages.includes(entry.stage)));
  return [...picked].sort((a, b) => Number(watched(b)) - Number(watched(a)) || b.score - a.score);
}
