import { useEffect, useRef } from "react";
import { useLocation } from "react-router";

import { TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import type { BlockName } from "../contract/index.ts";
import { alertsEnabled } from "../features/alerts/browserAlerts.ts";
import { useReplaying } from "../features/replay/replayContext.ts";
import { createLogger } from "../lib/logger.ts";
import { useExtraBlocks } from "./extraBlocks.ts";
import type { ExtraBlocks } from "./extraBlocks.ts";
import { usePrefs } from "./prefsContext.ts";
import { useServices } from "./servicesContext.ts";
import { usePageBackground } from "./usePageBackground.ts";

const log = createLogger("app.pageScope");

export type PageId = "squeeze" | "terminal";

export interface PageScope {
  readonly id: PageId;
  readonly path: string;
  readonly label: string;
  /** 这个页面用到的块：只同步这些，顶部告警条也只汇总这些。 */
  readonly blocks: readonly BlockName[];
}

/**
 * 各页面的订阅范围。`core`（系统状态与公告）由妖币扫描服务发布，说的是妖币页的数据源，归妖币页；
 * 终端页的数据源健康在 `market` 块里。
 */
export const PAGES: Readonly<Record<PageId, PageScope>> = {
  squeeze: { id: "squeeze", path: "/squeeze", label: "妖币雷达", blocks: ["squeeze", "core"] },
  terminal: { id: "terminal", path: "/terminal", label: "BTC 终端", blocks: TERMINAL_BLOCK_NAMES },
};

/** 不属于任何数据页面（登录页、未知路径）时：什么都不同步。 */
export const NO_BLOCKS: readonly BlockName[] = [];

export function pageOf(pathname: string): PageScope | null {
  const pages = Object.values(PAGES);
  return pages.find((page) => pathname === page.path || pathname.startsWith(`${page.path}/`)) ?? null;
}

/** 当前路由对应的页面；不在任何数据页面上为 null。 */
export function usePageScope(): PageScope | null {
  return pageOf(useLocation().pathname);
}

/** 哨兵提醒要用的两个块：开着提醒时在哪个页面都要同步。 */
const ALERT_BLOCKS: readonly BlockName[] = ["sentinels", "chain_sentinels"];

export interface ScopeState {
  /** 有开着的哨兵提醒。 */
  readonly alerting: boolean;
  /** 页面已经在后台待了一阵。 */
  readonly background: boolean;
  /** 别的功能登记要一直同步的块（见 extraBlocks.ts），例如开着的妖币提醒。 */
  readonly kept?: readonly BlockName[];
}

/**
 * 这会儿要同步哪些块：当前页面的，加上提醒要用的；页面在后台时没人看，只留提醒要用的。
 * 实时价不在这里：它走推送通道，通道一直开着。
 */
export function scopeBlocks(
  page: PageScope | null,
  { alerting, background, kept = NO_BLOCKS }: ScopeState,
): readonly BlockName[] {
  if (page === null) return NO_BLOCKS;
  const extra = [...(alerting ? ALERT_BLOCKS : NO_BLOCKS), ...kept];
  if (background) return extra;
  const missing = extra.filter((name) => !page.blocks.includes(name));
  return missing.length === 0 ? page.blocks : [...page.blocks, ...missing];
}

/**
 * 把要同步的块写进同步范围：切换页面、开关提醒、页面进出后台时只换轮询的块，实时通道不重连。
 * 从休眠里醒来时先全部移出再放回：每个块都重新对账，不拿停着的那段时间说成「数据过期」，也不补响。
 * 历史回放里没有轮询，页面在后台、休眠过都不必动它。
 */
export function useSyncScopeEffect(extraBlocks: ExtraBlocks): void {
  const { syncScope } = useServices();
  const { prefs } = usePrefs();
  const page = usePageScope();
  const { background: hidden, wakes } = usePageBackground();
  const replaying = useReplaying();
  const background = hidden && !replaying;
  const alerting = alertsEnabled(prefs);
  const extra = useExtraBlocks(extraBlocks);
  const handledWakes = useRef(wakes);
  useEffect(() => {
    const woke = handledWakes.current !== wakes && !replaying;
    handledWakes.current = wakes;
    const blocks = scopeBlocks(page, { alerting, background, kept: [...extra.values()].flat() });
    log.info("scope.applied", { page: page?.id ?? null, alerting, background, woke, blocks });
    if (woke) syncScope.setState(() => NO_BLOCKS);
    syncScope.setState(() => blocks);
  }, [alerting, background, extra, page, replaying, syncScope, wakes]);
}
