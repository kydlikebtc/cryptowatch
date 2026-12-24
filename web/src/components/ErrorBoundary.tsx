import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

import { createLogger } from "../lib/logger.ts";
import { StateView } from "./StateView.tsx";

const log = createLogger("ui.boundary");

/** 组件栈只留开头这么长：定位到是哪张卡就够了。 */
const STACK_MAX_CHARS = 1_000;

export interface ErrorBoundaryProps {
  /** 出错的是哪一块，写进日志。 */
  readonly area: string;
  /** 换了就再试一次（通常是这一块用的数据）；不给则只能手动重试。 */
  readonly resetKey?: unknown;
  readonly fallback: (retry: () => void) => ReactNode;
  readonly children: ReactNode;
}

interface State {
  readonly failed: boolean;
}

/** 接住子组件渲染时抛的错，换成替代内容：不接的话 React 会卸载整个页面。 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, State> {
  override state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  override componentDidCatch(error: unknown, info: ErrorInfo): void {
    log.error("ui.render_failed", {
      area: this.props.area,
      error: error instanceof Error ? error : String(error),
      stack: (info.componentStack ?? "").trim().slice(0, STACK_MAX_CHARS),
    });
  }

  /** prev.failed 为假说明错误正是这次的 resetKey 带来的：立刻再试只会再错一遍。 */
  override componentDidUpdate(prevProps: ErrorBoundaryProps, prev: State): void {
    if (!this.state.failed || !prev.failed || Object.is(prevProps.resetKey, this.props.resetKey)) return;
    log.info("ui.render_retried", { area: this.props.area, by: "data" });
    this.setState({ failed: false });
  }

  private readonly retry = (): void => {
    log.info("ui.render_retried", { area: this.props.area, by: "user" });
    this.setState({ failed: false });
  };

  override render(): ReactNode {
    return this.state.failed ? this.props.fallback(this.retry) : this.props.children;
  }
}

/** 一张卡（或它的内容区）出错时的占位。 */
export function CardError({ onRetry, auto }: { readonly onRetry: () => void; readonly auto: boolean }) {
  return (
    <StateView
      kind="error"
      title="这张卡显示出错了"
      detail={`其他卡片不受影响。${auto ? "有新数据时会自动重试，" : ""}也可以点「重试」。`}
      action={
        <button type="button" className="btn btn--mini" onClick={onRetry}>
          重试
        </button>
      }
    />
  );
}
