import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setLogSink } from "../lib/logger.ts";
import type { LogEntry } from "../lib/logger.ts";
import { ErrorBoundary } from "./ErrorBoundary.tsx";
import { IsolatedCards } from "./IsolatedCards.tsx";
import { Panel } from "./Panel.tsx";

/** 只在 broken 为真时抛错；用来模拟某一轮数据让卡片画不出来。 */
function Fragile({ broken, text = "正常内容" }: { readonly broken: boolean; readonly text?: string }) {
  if (broken) throw new Error("算不出来");
  return <p>{text}</p>;
}

beforeEach(() => {
  // React 会把接住的错误再写一遍控制台，测试里不需要。
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

describe("ErrorBoundary", () => {
  it("没有出错时原样显示内容", () => {
    render(
      <ErrorBoundary area="测试" fallback={() => <p>出错了</p>}>
        <Fragile broken={false} />
      </ErrorBoundary>,
    );
    expect(screen.getByText("正常内容")).toBeInTheDocument();
  });

  it("出错时显示替代内容，并记下位置、错误与组件栈", () => {
    const entries: LogEntry[] = [];
    setLogSink((entry) => {
      entries.push(entry);
    });
    render(
      <ErrorBoundary area="价格梯度图" fallback={() => <p>出错了</p>}>
        <Fragile broken />
      </ErrorBoundary>,
    );
    expect(screen.getByText("出错了")).toBeInTheDocument();
    const [entry] = entries.filter((row) => row.event === "ui.render_failed");
    expect(entry).toMatchObject({ level: "error", ctx: { area: "价格梯度图", error: "Error: 算不出来" } });
    expect(String(entry?.ctx["stack"])).toContain("Fragile");
  });

  it("resetKey 换了就自动再试；没换时保持替代内容", () => {
    const view = (key: number, broken: boolean) => (
      <ErrorBoundary area="测试" resetKey={key} fallback={() => <p>出错了</p>}>
        <Fragile broken={broken} />
      </ErrorBoundary>
    );
    const { rerender } = render(view(1, true));
    rerender(view(1, false));
    expect(screen.getByText("出错了")).toBeInTheDocument();
    rerender(view(2, false));
    expect(screen.getByText("正常内容")).toBeInTheDocument();
  });

  it("就是新的 resetKey 带来的错误：停在替代内容，不来回重试，也不漏到外层", () => {
    const view = (key: number, broken: boolean) => (
      <ErrorBoundary area="外层" fallback={() => <p>外层也倒了</p>}>
        <ErrorBoundary area="内层" resetKey={key} fallback={() => <p>出错了</p>}>
          <Fragile broken={broken} />
        </ErrorBoundary>
      </ErrorBoundary>
    );
    const { rerender } = render(view(1, false));
    rerender(view(2, true));
    expect(screen.getByText("出错了")).toBeInTheDocument();
    rerender(view(3, true));
    expect(screen.getByText("出错了")).toBeInTheDocument();
    expect(screen.queryByText("外层也倒了")).not.toBeInTheDocument();
  });
});

describe("Panel 的内容区", () => {
  it("内容出错时标题还在，点「重试」后恢复", async () => {
    const user = userEvent.setup();
    const view = (broken: boolean) => (
      <Panel title="资金费率">
        <Fragile broken={broken} />
      </Panel>
    );
    const { rerender } = render(view(true));
    expect(screen.getByRole("region", { name: "资金费率" })).toHaveTextContent("这张卡显示出错了");
    rerender(view(false));
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(screen.getByText("正常内容")).toBeInTheDocument();
  });

  it("给了 resetKey 才说会自动重试", () => {
    render(
      <>
        <Panel title="甲" resetKey={1}>
          <Fragile broken />
        </Panel>
        <Panel title="乙">
          <Fragile broken />
        </Panel>
      </>,
    );
    expect(screen.getByRole("region", { name: "甲" })).toHaveTextContent("有新数据时会自动重试");
    expect(screen.getByRole("region", { name: "乙" })).not.toHaveTextContent("自动重试");
  });
});

describe("IsolatedCards", () => {
  it("一张卡整个出错时只占它自己的位置，旁边的照常", async () => {
    const user = userEvent.setup();
    const view = (broken: boolean) => (
      <IsolatedCards>
        <Fragile broken={false} text="第一张" />
        <Fragile broken={broken} text="第二张" />
        {null}
        <Fragile broken={false} text="第三张" />
      </IsolatedCards>
    );
    const { rerender } = render(view(true));
    expect(screen.getByText("第一张")).toBeInTheDocument();
    expect(screen.getByText("第三张")).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    rerender(view(false));
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(screen.getByText("第二张")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
