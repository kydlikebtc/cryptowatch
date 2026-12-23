import { describe, expect, it, vi } from "vitest";

import { createStore } from "./store.ts";

describe("createStore", () => {
  it("setState 产生新状态并通知订阅者", () => {
    const store = createStore({ n: 1 });
    const listener = vi.fn();
    const off = store.subscribe(listener);
    const before = store.getState();
    store.setState((s) => ({ n: s.n + 1 }));
    expect(store.getState()).toEqual({ n: 2 });
    expect(before).toEqual({ n: 1 });
    expect(listener).toHaveBeenCalledTimes(1);
    off();
    store.setState(() => ({ n: 3 }));
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("返回同一个引用时不通知", () => {
    const store = createStore({ n: 1 });
    const listener = vi.fn();
    store.subscribe(listener);
    store.setState((s) => s);
    expect(listener).not.toHaveBeenCalled();
  });
});
