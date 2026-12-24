import { useId } from "react";
import type { ReactNode } from "react";

import { CardError, ErrorBoundary } from "./ErrorBoundary.tsx";

export interface PanelProps {
  readonly title: string;
  /** 标题右侧的补充说明。 */
  readonly meta?: ReactNode;
  readonly actions?: ReactNode;
  readonly children: ReactNode;
  readonly className?: string;
  /** 内容出错后，它换了就自动再试（通常是这张卡用的数据）。 */
  readonly resetKey?: unknown;
}

/** 带标题栏的内容面板；作为 region 地标暴露给读屏与测试。内容出错时只有内容区换成提示。 */
export function Panel({ title, meta, actions, children, className, resetKey }: PanelProps) {
  const headingId = useId();
  return (
    <section className={className ? `panel ${className}` : "panel"} aria-labelledby={headingId}>
      <div className="panel__head">
        <h2 className="panel__title" id={headingId}>
          {title}
        </h2>
        {meta ? <div className="panel__meta">{meta}</div> : null}
        {actions ? <div className="panel__actions">{actions}</div> : null}
      </div>
      <div className="panel__body">
        <ErrorBoundary
          area={title}
          resetKey={resetKey}
          fallback={(retry) => <CardError onRetry={retry} auto={resetKey !== undefined} />}
        >
          {children}
        </ErrorBoundary>
      </div>
    </section>
  );
}
