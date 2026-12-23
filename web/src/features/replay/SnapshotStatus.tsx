import { useSyncExternalStore } from "react";

import { NO_BLOCKS, usePageScope } from "../../app/pageScope.ts";
import { APP_CONFIG } from "../../config.ts";
import type { BlockName } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlocksState } from "../../data/blockStore.ts";
import type { ReplayStore } from "../../data/replayStore.ts";
import { fmtDateTime } from "../../lib/format.ts";
import { ageLevel } from "../health/health.ts";
import { TERMINAL_BLOCK_LABEL } from "../terminal/blockMeta.ts";
import { BEIJING, fmtBeijing } from "./replayTime.ts";

const SEP = "、";
const OTHER_LABELS: Readonly<Partial<Record<BlockName, string>>> = { squeeze: "妖币雷达", core: "系统状态" };
const LABELS: Readonly<Partial<Record<BlockName, string>>> = { ...OTHER_LABELS, ...TERMINAL_BLOCK_LABEL };

function labelOf(name: BlockName): string {
  return LABELS[name] ?? name;
}

/** 当前页面用到的块里，处于某个状态的那些的中文名。 */
function named(states: BlocksState, blocks: readonly BlockName[], status: "no_data" | "error"): string {
  return blocks
    .filter((name) => states[name].status === status)
    .map(labelOf)
    .join(SEP);
}

/** 横幅里的一句话：还在读、哪些块当时没有快照、哪些块显示不了。 */
export function SnapshotStatus({ store }: { readonly store: ReplayStore }) {
  const states = useSyncExternalStore(store.subscribe, store.getState);
  const blocks = usePageScope()?.blocks ?? NO_BLOCKS;
  const loading = blocks.some((name) => states[name].status === "loading" || states[name].status === "idle");
  const missing = named(states, blocks, "no_data");
  const failed = named(states, blocks, "error");
  return (
    <span className="replay__status" role="status">
      {loading ? <span>读取中…</span> : null}
      {missing !== "" ? <span>{`该时刻没有快照：${missing}`}</span> : null}
      {failed !== "" ? <span className="replay__failed">{`无法显示：${failed}`}</span> : null}
    </span>
  );
}

/** 列名字时最多列几个，再多就只说块数。 */
const MAX_NAMED = 3;

interface Older {
  readonly name: BlockName;
  readonly generatedMs: number;
}

/**
 * 当时一直在正常更新、但归档里留下的内容早了不止一个周期的块。真停更的不算：
 * 那些卡片自己会标「数据过期」。
 */
function olderBlocks(states: BlocksState, blocks: readonly BlockName[], atMs: number): readonly Older[] {
  return blocks.flatMap((name) => {
    const state = states[name];
    const { envelope } = state;
    const confirmedMs = confirmedMsOf(state);
    if (envelope === null || confirmedMs === null || state.status !== "ready") return [];
    const fresh = (ms: number): boolean =>
      ageLevel(ms, envelope.cadence_s, atMs, APP_CONFIG.health) === "fresh";
    return fresh(confirmedMs) && !fresh(envelope.generated_ms) ? [{ name, generatedMs: envelope.generated_ms }] : [];
  });
}

/** 归档不是每一刻都有：说清楚哪些卡片的内容比正在看的时刻早、早到什么时候、为什么。 */
export function OlderContent({ store, atMs }: { readonly store: ReplayStore; readonly atMs: number }) {
  const states = useSyncExternalStore(store.subscribe, store.getState);
  const older = olderBlocks(states, usePageScope()?.blocks ?? NO_BLOCKS, atMs);
  if (older.length === 0) return null;
  const who = older.length > MAX_NAMED ? `${older.length} 块数据` : older.map(({ name }) => labelOf(name)).join(SEP);
  const earliest = fmtBeijing(Math.min(...older.map(({ generatedMs }) => generatedMs)));
  return (
    <span>
      {`${who}的内容生成于更早的时刻（最早 ${earliest}），卡片上标的是内容的时刻：没有变化的沿用上一份，7 天以前的快照每 5 分钟只留一份。`}
    </span>
  );
}

/** 每个块实际用的是哪一份快照。内容没变的块不会重复存，抽稀掉的也并进留下的那份，所以可能生成得很早。 */
export function SnapshotDetails({ store }: { readonly store: ReplayStore }) {
  const snapshots = useSyncExternalStore(store.subscribe, store.getSnapshots);
  const blocks = usePageScope()?.blocks ?? NO_BLOCKS;
  return (
    <details className="replay__details">
      <summary>快照明细</summary>
      <table className="replay__table">
        <thead>
          <tr>
            <th scope="col">数据</th>
            <th scope="col">内容生成于</th>
            <th scope="col" title="中继到这一刻为止都还在收到这块数据；内容是「内容生成于」那一刻的">
              最后确认
            </th>
          </tr>
        </thead>
        <tbody>
          {blocks.map((name) => (
            <tr key={name}>
              <th scope="row">{labelOf(name)}</th>
              <td className="num">{fmtDateTime(snapshots[name]?.generatedMs, BEIJING)}</td>
              <td className="num">{fmtDateTime(snapshots[name]?.lastSeenMs, BEIJING)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
