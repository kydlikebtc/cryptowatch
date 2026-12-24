import { Children } from "react";
import type { ReactNode } from "react";

import { CardError, ErrorBoundary } from "./ErrorBoundary.tsx";
import { Panel } from "./Panel.tsx";

export interface IsolatedCardsProps {
  /** 换了就让出错的卡再试一次。 */
  readonly resetKey?: unknown;
  /** 出错那一格换成什么；不给则是一张写明出错的空卡片。 */
  readonly fallback?: (retry: () => void) => ReactNode;
  readonly children: ReactNode;
}

function brokenCard(retry: () => void): ReactNode {
  return (
    <Panel title="卡片出错" className="panel--plain">
      <CardError onRetry={retry} auto={false} />
    </Panel>
  );
}

/**
 * 给每个子元素各套一层错误边界，不多出任何标签，所以不影响排版。
 * 卡片内容区的错由 Panel 自己接；这一层接的是卡片外壳里的错（那时连标题都画不出来）。
 */
export function IsolatedCards({ resetKey, fallback = brokenCard, children }: IsolatedCardsProps) {
  return Children.map(children, (card) => (
    <ErrorBoundary area="card" resetKey={resetKey} fallback={fallback}>
      {card}
    </ErrorBoundary>
  ));
}
