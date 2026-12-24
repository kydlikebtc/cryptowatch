import { fmtAge } from "../../lib/format.ts";
import type { TerminalBlockName } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockView } from "./blockMeta.ts";

/**
 * 有些卡片的数据来自两个服务各发的一块：行情侧（行情服务）与链上侧（链上持仓服务）。
 * 两块各自可能缺失、出错或过期，互不影响；这里是「缺了哪一侧、怎么跟用户说」的纯逻辑。
 */
export type SourceSide = "market" | "chain";

export const SIDE_TEXT: Readonly<Record<SourceSide, string>> = { market: "行情侧", chain: "链上侧" };

const OTHER: Readonly<Record<SourceSide, SourceSide>> = { market: "chain", chain: "market" };

type AnyView = BlockView<TerminalBlockName>;

export interface SideNotice {
  readonly side: SourceSide;
  readonly text: string;
  /** 加载失败时给「重试」按钮。 */
  readonly retry: boolean;
}

/** 这一侧还没有数据、也还没有结论（第一轮请求在路上）。 */
export function isPending({ state }: AnyView): boolean {
  return state.envelope === null && (state.status === "idle" || state.status === "loading");
}

function missingNotice(side: SourceSide, { state }: AnyView, replaying: boolean): SideNotice {
  const name = SIDE_TEXT[side];
  const only = `当前只显示${SIDE_TEXT[OTHER[side]]}。`;
  if (state.status === "no_data" && replaying) {
    return { side, text: `${name}在该时刻没有快照，${only}`, retry: false };
  }
  if (state.status === "no_data") {
    return { side, text: `${name}暂无数据：计算节点还没有推送过，${only}`, retry: false };
  }
  return { side, text: `${name}加载失败：${state.error ?? "未知错误。"}${only}`, retry: true };
}

export type SideViews = Readonly<Record<SourceSide, AnyView>>;

const SIDES: readonly SourceSide[] = ["market", "chain"];

/** 有数据的那几侧是不是全都过期了：是的话整张卡压暗，不再逐侧说明。 */
export function allStale(views: SideViews): boolean {
  const present = SIDES.filter((side) => views[side].payload !== null);
  return present.length > 0 && present.every((side) => views[side].level === "stale");
}

/** 单独过期的那一侧；没有，或者整张卡都过期时为 null。 */
export function staleSide(views: SideViews): SourceSide | null {
  if (allStale(views)) return null;
  return SIDES.find((side) => views[side].level === "stale") ?? null;
}

/**
 * 要在卡片正文上方说明的事：哪一侧缺数据、哪一侧单独过期。两侧都没有数据时由整张卡的占位说明。
 * 还在加载的一侧只在标题栏标「加载中」：两块几乎同时到，正文里闪一行说明会把内容顶得跳一下。
 * replaying 为真时页面正在显示某个历史时刻：缺数据说的是那个时刻没有，不是「还没推送」。
 */
export function sideNotices(views: SideViews, staleHint: string, replaying: boolean): readonly SideNotice[] {
  const stale = staleSide(views);
  return SIDES.flatMap((side): SideNotice[] => {
    const view = views[side];
    if (isPending(view)) return [];
    if (view.state.envelope === null) return [missingNotice(side, view, replaying)];
    if (side !== stale) return [];
    const age = fmtAge(view.nowMs - (confirmedMsOf(view.state) ?? view.state.envelope.generated_ms));
    return [{ side, text: `${SIDE_TEXT[side]}数据过期（最后更新于 ${age}），${staleHint}`, retry: false }];
  });
}

/** 两侧都没有数据时，用哪一侧的状态说明整张卡：能重试的错误优先，其次还在加载的，都没有推送才说「暂无数据」。 */
export function leadSide(views: SideViews): SourceSide {
  const failed = SIDES.find((side) => views[side].state.status === "error");
  return failed ?? SIDES.find((side) => isPending(views[side])) ?? "market";
}
