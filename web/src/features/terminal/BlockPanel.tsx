import type { ReactNode } from "react";

import { useServices } from "../../app/servicesContext.ts";
import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import type { EnvelopeByBlock, TerminalBlockName } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import { fmtAge, fmtTime } from "../../lib/format.ts";
import type { CardId } from "../health/sourceCards.ts";
import { SourceTag } from "../health/SourceTag.tsx";
import { useReplaying } from "../replay/replayContext.ts";
import { TERMINAL_BLOCK_LABEL, useBlockView } from "./blockMeta.ts";
import type { BlockView } from "./blockMeta.ts";

const LEVEL_TEXT = { delayed: "数据延迟", stale: "数据过期" } as const;

/** 卡片标题右侧：内容的生成时刻，以及延迟 / 过期 / 刷新失败的标记。 */
export function BlockFreshness<N extends TerminalBlockName>({ view }: { readonly view: BlockView<N> }) {
  const { state, level, nowMs } = view;
  const envelope = state.envelope;
  if (envelope === null) return null;
  const confirmed = fmtAge(nowMs - (confirmedMsOf(state) ?? envelope.generated_ms));
  return (
    <span className="fresh">
      {level !== null && level !== "fresh" ? (
        <span
          className={`fresh__tag fresh__tag--${level}`}
          role="status"
          title={`最后更新于 ${confirmed}，正常每 ${envelope.cadence_s} 秒更新一次`}
        >
          {LEVEL_TEXT[level]}
        </span>
      ) : null}
      {state.error !== null ? (
        <span className="fresh__tag fresh__tag--delayed" role="status" title={state.error}>
          刷新失败
        </span>
      ) : null}
      <span className="fresh__time num" title={`生成于 ${fmtAge(nowMs - envelope.generated_ms)}`}>
        {fmtTime(envelope.generated_ms)}
      </span>
    </span>
  );
}

/** 块还没有数据时卡片正文的占位：无数据 / 出错（带重试）/ 加载中。 */
export function EmptyBody<N extends TerminalBlockName>({ name, view }: { readonly name: N; readonly view: BlockView<N> }) {
  const { blockStore } = useServices();
  const replaying = useReplaying();
  const { state } = view;
  const label = TERMINAL_BLOCK_LABEL[name];
  if (state.status === "no_data" && replaying) {
    return (
      <StateView
        kind="no_data"
        title="该时刻没有快照"
        detail={`归档里没有这个时刻的${label}数据：当时可能还没有上线，或计算节点停着。`}
      />
    );
  }
  if (state.status === "no_data") {
    return (
      <StateView
        kind="no_data"
        title="暂无数据"
        detail={`计算节点还没有推送过${label}数据，首轮计算完成后会自动出现。`}
      />
    );
  }
  if (state.status === "error") {
    return (
      <StateView
        kind="error"
        title="数据加载失败"
        detail={state.error ?? "未知错误"}
        action={
          <button
            type="button"
            className="btn btn--mini"
            disabled={state.refreshing}
            onClick={() => {
              void blockStore.refresh(name);
            }}
          >
            重试
          </button>
        }
      />
    );
  }
  return <StateView kind="loading" title={`正在加载${label}数据…`} />;
}

export interface BlockPanelProps<N extends TerminalBlockName> {
  /** 这张卡订阅的块（只订阅这一个）。 */
  readonly name: N;
  /** 卡片代号：据此标出它用到的数据源有没有断开。 */
  readonly card: CardId;
  readonly title: string;
  readonly className?: string;
  /** 卡片底部的小字口径说明。 */
  readonly note?: (payload: EnvelopeByBlock[N]["payload"]) => ReactNode;
  readonly children: (payload: EnvelopeByBlock[N]["payload"]) => ReactNode;
}

type PayloadViewProps<P> = {
  readonly payload: P;
  readonly note: ((payload: P) => ReactNode) | undefined;
  readonly render: (payload: P) => ReactNode;
};

/** 单独成一个组件：内容与小字在 Panel 的错误边界之内计算，算不出来也只影响这张卡。 */
function PayloadView<P>({ payload, note, render }: PayloadViewProps<P>) {
  return (
    <>
      {render(payload)}
      {note ? <p className="panel__note">{note(payload)}</p> : null}
    </>
  );
}

/** 终端页卡片的统一外壳：订阅一个块，处理加载 / 无数据 / 出错，并在标题栏标记延迟与过期。 */
export function BlockPanel<N extends TerminalBlockName>(props: BlockPanelProps<N>) {
  const { name, card, title, className, note, children } = props;
  const view = useBlockView(name);
  const stale = view.level === "stale" ? " panel--stale" : "";
  return (
    <Panel
      title={title}
      className={`${className ?? ""}${stale}`.trim() || "panel--plain"}
      actions={
        <span className="fresh fresh--head">
          <SourceTag card={card} />
          <BlockFreshness view={view} />
        </span>
      }
      resetKey={view.payload}
    >
      {view.payload === null ? (
        <EmptyBody name={name} view={view} />
      ) : (
        <PayloadView payload={view.payload} note={note} render={children} />
      )}
    </Panel>
  );
}
