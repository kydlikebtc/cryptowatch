import { useEffect } from "react";
import { useLocation } from "react-router";

import { TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import type { BlockName } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { useServices } from "./servicesContext.ts";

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

/** 把当前页面的块清单写进同步范围：切换页面时只换轮询的块，实时通道不重连。 */
export function useSyncScopeEffect(): void {
  const { syncScope } = useServices();
  const page = usePageScope();
  const blocks = page?.blocks ?? NO_BLOCKS;
  useEffect(() => {
    log.info("scope.applied", { page: page?.id ?? null, blocks });
    syncScope.setState(() => blocks);
  }, [blocks, page?.id, syncScope]);
}
