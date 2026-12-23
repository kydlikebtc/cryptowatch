import { useMemo } from "react";
import type { ReactNode } from "react";

import { useServices } from "../../app/servicesContext.ts";
import { Panel } from "../../components/Panel.tsx";
import type { EnvelopeByBlock, TerminalBlockName } from "../../contract/index.ts";
import { useReplaying } from "../replay/replayContext.ts";
import { BlockFreshness, EmptyBody } from "./BlockPanel.tsx";
import { useBlockView } from "./blockMeta.ts";
import { SIDE_TEXT, allStale, isPending, leadSide, sideNotices, staleSide } from "./sides.ts";
import type { SideNotice, SideViews, SourceSide } from "./sides.ts";

import "./market-chain.css";

const SIDES: readonly SourceSide[] = ["market", "chain"];

type PayloadOf<N extends TerminalBlockName> = EnvelopeByBlock[N]["payload"];

export interface MarketChainPanelProps<M extends TerminalBlockName, C extends TerminalBlockName, T> {
  /** 行情侧与链上侧各自的块。 */
  readonly market: M;
  readonly chain: C;
  readonly title: string;
  readonly className: string;
  /** 把两块合成一份；至少有一块时不返回 null。必须是稳定引用（模块级纯函数）。 */
  readonly merge: (market: PayloadOf<M> | null, chain: PayloadOf<C> | null) => T | null;
  /** 只有一侧过期时接在说明后面的一句：对这张卡意味着什么。 */
  readonly staleHint: string;
  readonly note: (merged: T) => ReactNode;
  /** 第二个参数是单独过期的那一侧；没有，或整张卡都过期时为 null。 */
  readonly children: (merged: T, stale: SourceSide | null) => ReactNode;
}

/** 标题栏右侧：两侧各自的更新时间与延迟 / 过期标记；还在路上的标「加载中」，没有数据的一侧不显示。 */
function SidesFreshness({ views }: { readonly views: SideViews }) {
  return (
    <span className="sides">
      {SIDES.filter((side) => views[side].payload !== null || isPending(views[side])).map((side) => (
        <span key={side} className="sides__item">
          <span className="sides__name">{SIDE_TEXT[side]}</span>
          {isPending(views[side]) ? <span className="fresh__time">加载中</span> : <BlockFreshness view={views[side]} />}
        </span>
      ))}
    </span>
  );
}

interface NoticesProps {
  readonly notices: readonly SideNotice[];
  readonly onRetry: (side: SourceSide) => void;
}

function Notices({ notices, onRetry }: NoticesProps) {
  return notices.map(({ side, text, retry }) => (
    <p key={side} className="sides__notice" role="note">
      {text}
      {retry ? (
        <button
          type="button"
          className="btn btn--mini"
          onClick={() => {
            onRetry(side);
          }}
        >
          重试
        </button>
      ) : null}
    </p>
  ));
}

/**
 * 数据来自行情侧、链上侧两块的卡片外壳：任一块缺失时只显示另一块并说明缺了什么；
 * 只有一侧过期时标在那一侧，两侧都过期才压暗整张卡。单块的卡片用 BlockPanel。
 */
export function MarketChainPanel<M extends TerminalBlockName, C extends TerminalBlockName, T>(
  props: MarketChainPanelProps<M, C, T>,
) {
  const { market, chain, title, className, merge, staleHint, note, children } = props;
  const { blockStore } = useServices();
  const replaying = useReplaying();
  const marketView = useBlockView(market);
  const chainView = useBlockView(chain);
  const views: SideViews = { market: marketView, chain: chainView };
  const merged = useMemo(
    () => merge(marketView.payload, chainView.payload),
    [merge, marketView.payload, chainView.payload],
  );
  const lead = leadSide(views);
  return (
    <Panel
      title={title}
      className={allStale(views) ? `${className} panel--stale` : className}
      actions={merged === null ? null : <SidesFreshness views={views} />}
    >
      {merged === null ? (
        <EmptyBody name={lead === "market" ? market : chain} view={views[lead]} />
      ) : (
        <>
          <Notices
            notices={sideNotices(views, staleHint, replaying)}
            onRetry={(side) => {
              void blockStore.refresh(side === "market" ? market : chain);
            }}
          />
          {children(merged, staleSide(views))}
          <p className="panel__note">{note(merged)}</p>
        </>
      )}
    </Panel>
  );
}
