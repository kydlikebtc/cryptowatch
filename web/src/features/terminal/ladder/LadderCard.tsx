import { useEffect, useMemo, useState } from "react";

import { useLivePrice, useNow } from "../../../app/hooks.ts";
import { usePersistedState } from "../../../app/usePersistedState.ts";
import { APP_CONFIG } from "../../../config.ts";
import type { LadderBlock } from "../../../contract/index.ts";
import { createLogger } from "../../../lib/logger.ts";
import { MarketChainPanel } from "../MarketChainPanel.tsx";
import type { SourceSide } from "../sides.ts";
import { styleCategories } from "./categories.ts";
import { CategoryBar, HiddenNotice, ViewToggle } from "./LadderControls.tsx";
import { NO_FILTER, PREFS_KEY, PrefsSchema, toggledOff } from "./ladderPrefs.ts";
import type { LadderPrefs } from "./ladderPrefs.ts";
import { LadderRows } from "./LadderRows.tsx";
import { buildLadder } from "./layout.ts";
import type { LadderLayout } from "./layout.ts";
import { mergeLadders } from "./mergeLadder.ts";
import type { MergedLadder } from "./mergeLadder.ts";

import "./ladder-merge.css";

const log = createLogger("terminal.ladder");

function countByCategory(block: LadderBlock): ReadonlyMap<string, number> {
  const counts = new Map<string, number>();
  for (const item of [...block.upcoming, ...block.past]) counts.set(item.cat, (counts.get(item.cat) ?? 0) + 1);
  return counts;
}

/** 悬停与固定两种「打开」状态：悬停随鼠标 / 焦点走，点击固定（再点一次或按 Esc 关闭）。 */
function useOpenItem() {
  const [hovered, setHovered] = useState<string | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  useEffect(() => {
    if (pinned === null) return undefined;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") setPinned(null);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [pinned]);
  const onToggle = (id: string): void => {
    // 触屏上「悬停」与「点击」会连着触发：取消固定时把悬停也清掉，才能真的关上。
    if (pinned === id) setHovered(null);
    setPinned(pinned === id ? null : id);
  };
  return { openId: hovered ?? pinned, pinnedId: pinned, onHover: setHovered, onToggle };
}

/** 工具条右侧的一行小字：步长、条数、折叠数，以及视野截断的情况。 */
function metaText(layout: LadderLayout, viewPct: number, clipping: boolean): string {
  const parts = [`每档 $${layout.step}`, `${layout.total} 条`];
  if (layout.hidden > 0) parts.push(`折叠 ${layout.hidden}`);
  if (!clipping) parts.push("全部价位");
  else if (layout.clipped > 0) parts.push(`现价 ±${viewPct}% 外另有 ${layout.clipped} 条`);
  else parts.push(`现价 ±${viewPct}% 内`);
  return parts.join(" · ");
}

function emptyText(block: LadderBlock, layout: LadderLayout): string {
  if (block.upcoming.length + block.past.length === 0) return "本轮没有结构条目";
  if (layout.clipped > 0) return `现价 ±${block.view_pct}% 内没有条目，可以切到「显示全部」查看更远的价位`;
  return "所有类别都已关闭";
}

/** 类别开关、「显示全部」与实时价 → 要画的行。截断以现价为中心：没有现价就无从截断。 */
function useLadderLayout(block: LadderBlock, off: ReadonlySet<string>, showAll: boolean) {
  const live = useLivePrice();
  const price = live.price ?? block.price;
  const clipping = !showAll && price !== null;
  const layout = useMemo(() => {
    const enabled = new Set(block.categories.map((c) => c.id).filter((id) => !off.has(id)));
    const viewPct = clipping ? block.view_pct : null;
    const input = { upcoming: block.upcoming, past: block.past, price, bucketUsd: block.bucket_usd, enabled, viewPct };
    return buildLadder(input, APP_CONFIG.terminal.ladder);
  }, [block, off, price, clipping]);
  return { live, price, clipping, layout };
}

/** 类别的色标与样式；staleSide 是单独过期的那一侧，它的类别标成过期。 */
function useCategoryStyles({ block, sideOf }: MergedLadder, staleSide: SourceSide | null) {
  return useMemo(() => {
    const stale = [...sideOf].filter(([, side]) => side === staleSide).map(([id]) => id);
    return styleCategories(block.categories, new Set(stale));
  }, [block.categories, sideOf, staleSide]);
}

/** 两块撞了类别 id：契约不允许，图上看不出来（条目并进同一类），所以留一条日志。 */
function useConflictLog(conflicts: readonly string[]): void {
  useEffect(() => {
    if (conflicts.length > 0) log.warn("ladder.category_conflict", { ids: conflicts });
  }, [conflicts]);
}

interface LadderBarProps {
  readonly block: LadderBlock;
  readonly categories: ReturnType<typeof useCategoryStyles>;
  readonly off: ReadonlySet<string>;
  readonly showAll: boolean;
  readonly setPrefs: (change: (prev: LadderPrefs) => LadderPrefs) => void;
  readonly meta: string;
  readonly hasPrice: boolean;
}

/** 图上方的工具条：类别开关、已隐藏几类、步长与条数、「显示全部」。 */
function LadderBar({ block, categories, off, showAll, setPrefs, meta, hasPrice }: LadderBarProps) {
  const counts = useMemo(() => countByCategory(block), [block]);
  return (
    <div className="ladder__bar">
      <CategoryBar
        categories={categories}
        counts={counts}
        off={off}
        onToggle={(id) => {
          setPrefs((prev) => ({ ...prev, off: toggledOff(prev.off, id) }));
        }}
      />
      <div className="ladder__view">
        <HiddenNotice
          count={block.categories.filter((category) => off.has(category.id)).length}
          onRestore={() => {
            setPrefs((prev) => ({ ...prev, off: [] }));
          }}
        />
        <span className="ladder__meta num" data-testid="ladder-meta">
          {meta}
        </span>
        <ViewToggle
          viewPct={block.view_pct}
          showAll={showAll}
          disabled={!hasPrice}
          onChange={(next) => {
            setPrefs((prev) => ({ ...prev, showAll: next }));
          }}
        />
      </div>
    </div>
  );
}

interface LadderBodyProps {
  readonly merged: MergedLadder;
  readonly staleSide: SourceSide | null;
}

function LadderBody({ merged, staleSide }: LadderBodyProps) {
  const { block } = merged;
  useConflictLog(merged.conflicts);
  const categories = useCategoryStyles(merged, staleSide);
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const [prefs, setPrefs] = usePersistedState(PREFS_KEY, PrefsSchema, NO_FILTER);
  const { showAll } = prefs;
  const off = useMemo(() => new Set(prefs.off), [prefs.off]);
  const open = useOpenItem();
  const { live, price, clipping, layout } = useLadderLayout(block, off, showAll);
  // ladder-1.0 的 payload 没有「已发生」一侧：只画一列。
  const hasPast = block.past.length > 0 || block.categories.some((category) => category.side === "past");
  const rowCtx = { ...open, categories, step: layout.step, hasPast, nowMs, live };
  const meta = metaText(layout, block.view_pct, clipping);
  return (
    <div className="ladder">
      <LadderBar {...{ block, categories, off, showAll, setPrefs, meta }} hasPrice={price !== null} />
      <div className="ladder__grid">
        <div className={hasPast ? "ladder__cols ladder__cols--past" : "ladder__cols"} aria-hidden="true">
          {hasPast ? <span>已发生</span> : null}
          <span>
            价位<span className="ladder__colsub"> · 距现价</span>
          </span>
          <span>参考价位</span>
        </div>
        {layout.rows.length === 0 ? (
          <p className="ladder__empty tone-na">{emptyText(block, layout)}</p>
        ) : (
          <LadderRows rows={layout.rows} ctx={{ ...rowCtx, hasSnapshot: block.price !== null }} />
        )}
      </div>
    </div>
  );
}

/** 左列各类留多久，数字来自服务端的规则文件（测试里逐个对过，规则改了这里也要改）。 */
const MARKET_NOTE =
  "行情侧：左列是已经发生的结构（拐点、破位、背离与套单）：破位与目标位留 30 天；拐点每级只列最近 5 个，同样不早于 30 天；背离出结论后留 72 小时，已失效的不列；套单进场满 72 小时后不再列。右列是当前仍在参考的价位，其中只有裸 POC 与未命中的目标位是此后没再碰过的；优先级为月 > 周 > 日，POC > VAH / VAL，期权按该交割日 OI 占比。";
const CHAIN_NOTE =
  "链上侧：左列最多列近 72 小时，条数满了就只留最近的（聪明钱动向只有最近 40 条，活跃时只覆盖一两个小时；大户强平 20 条；已扫的估算带 60 条）；HL 清算密集位、成本带与大户强平是已跟踪地址的实测；虚线框的条目（清算估算带、CEX 估算批次）是用公开数据推算的，不是交易所的实际持仓或强平价；聪明钱动向为实验规则。";

/** 卡片底部的口径：只说在场的那几侧。 */
function noteText({ block, sideOf, ruleVersions }: MergedLadder): string {
  const { perSideMax } = APP_CONFIG.terminal.ladder;
  const sides = new Set(sideOf.values());
  const versions = ruleVersions.length === 0 ? "" : `（${ruleVersions.join("、")}）`;
  return [
    sides.has("market") ? MARKET_NOTE : "",
    sides.has("chain") ? CHAIN_NOTE : "",
    sides.size > 1 ? "现价、桶宽与视野以行情侧为准。" : "",
    `条目优先级为自定基线${versions}。每档每侧最多显示 ${perSideMax} 条：先保证每个类别出一条优先级最高的，再按优先级补齐；左列同一档里按发生时间从近到远排。默认只显示现价 ±${block.view_pct}% 内的条目（自定基线）。悬停或点击条目查看明细；已确认拐点的时间是确认时刻（极值本身更早），HL 大户强平是发现时刻（实际更早），其余为发生时刻。`,
  ].join("");
}

/** 价格梯度图：行情侧（ladder）与链上侧（chain_ladder）两块合成一张图，现价行随实时价移动。 */
export function LadderCard() {
  return (
    <MarketChainPanel
      market="ladder"
      chain="chain_ladder"
      card="ladder"
      title="价格梯度图"
      className="panel--ladder"
      merge={mergeLadders}
      staleHint="对应条目已压暗，价位可能已经变了。"
      note={noteText}
    >
      {(merged, staleSide) => <LadderBody merged={merged} staleSide={staleSide} />}
    </MarketChainPanel>
  );
}
