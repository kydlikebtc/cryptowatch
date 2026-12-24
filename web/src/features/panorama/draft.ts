import type { Store } from "../../lib/store.ts";
import type { Viewport } from "./geometry/viewport.ts";
import type { Cursor } from "./model/cursor.ts";

export interface FrameTimer {
  readonly request: (callback: () => void) => number;
  readonly cancel: (id: number) => void;
}

export interface DraftDeps {
  readonly viewport: Store<Viewport | null>;
  readonly cursor: Store<Cursor | null>;
  readonly frame: FrameTimer;
}

/** 草稿 + 按帧提交：读到的永远是最新草稿，写入每帧只落库一次。 */
export function createDraft(deps: DraftDeps) {
  let viewport: Viewport | null = null;
  let cursor: { readonly value: Cursor | null } | null = null;
  let pending: number | null = null;
  const flush = (): void => {
    pending = null;
    const nextViewport = viewport;
    const nextCursor = cursor;
    viewport = null;
    cursor = null;
    if (nextViewport !== null) deps.viewport.setState(() => nextViewport);
    if (nextCursor !== null) deps.cursor.setState(() => nextCursor.value);
  };
  const schedule = (): void => {
    pending ??= deps.frame.request(flush);
  };
  return {
    viewport: () => viewport ?? deps.viewport.getState(),
    cursor: () => (cursor === null ? deps.cursor.getState() : cursor.value),
    setViewport: (next: Viewport): void => {
      viewport = next;
      schedule();
    },
    setCursor: (next: Cursor | null): void => {
      cursor = { value: next };
      schedule();
    },
    /** 立即换掉光标，不等下一帧：几何变了，旧光标多留一帧就会显示别的时刻的明细。 */
    replaceCursor: (next: Cursor | null): void => {
      if (cursor !== null) cursor = { value: next };
      deps.cursor.setState(() => next);
    },
    dispose: (): void => {
      if (pending !== null) deps.frame.cancel(pending);
      pending = null;
    },
  };
}

export type Draft = ReturnType<typeof createDraft>;
