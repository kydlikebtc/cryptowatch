import { useCallback, useEffect, useState } from "react";
import type { KeyboardEvent } from "react";

import type { PanoramaViewId } from "../../../contract/index.ts";
import { createStore } from "../../../lib/store.ts";
import type { Store } from "../../../lib/store.ts";
import { createStageController } from "../controller.ts";
import type { StageController } from "../controller.ts";
import type { Viewport } from "../geometry/viewport.ts";
import type { Cursor } from "../model/cursor.ts";
import type { DrawnHeat } from "../model/heat.ts";
import type { PriceTail } from "../model/live.ts";

/** 一张全景图的交互状态：视口与光标各一个 store，光标移动不会让画布重绘。 */
export interface StageHandle {
  readonly viewport: Store<Viewport | null>;
  readonly cursor: Store<Cursor | null>;
  readonly controller: StageController;
  /** 画布上实际画出来的热图（过密时已合并）；图例在画布外面，靠它拿到同一个满色基准。 */
  readonly drawn: Store<DrawnHeat | null>;
  /** 打开页面以来收到的实时价（最近两小时），只供未收盘的那一根用。 */
  readonly tail: Store<PriceTail>;
}

function createHandle(): StageHandle {
  const viewport = createStore<Viewport | null>(null);
  const cursor = createStore<Cursor | null>(null);
  const frame = {
    request: (callback: () => void) => requestAnimationFrame(callback),
    cancel: (id: number) => {
      cancelAnimationFrame(id);
    },
  };
  const drawn = createStore<DrawnHeat | null>(null);
  const tail = createStore<PriceTail>([]);
  return { viewport, cursor, controller: createStageController({ viewport, cursor, frame }), drawn, tail };
}

/** onWiden：已经缩到头还连着往外滚时，换到给出的更长周期。 */
export function useStage(onWiden: (id: PanoramaViewId) => void): StageHandle {
  const [handle] = useState(createHandle);
  useEffect(() => {
    handle.controller.setWiden(onWiden);
  }, [handle, onWiden]);
  useEffect(() => () => {
    handle.controller.dispose();
  }, [handle]);
  return handle;
}

/** 页面停止滚动这么久之后，落在图上的滚轮才算是冲着图来的（毫秒）。 */
const PAGE_SCROLL_MS = 200;

/**
 * 认出「正在滚整页、指针刚好滚到图上」：这一串滚轮不能算作连滚换周期，直到停下来为止。
 */
function createScrollGuard(): { readonly isPassing: (atMs: number) => boolean; readonly dispose: () => void } {
  let scrolledMs = Number.NEGATIVE_INFINITY;
  let wheelMs = Number.NEGATIVE_INFINITY;
  let passing = false;
  const onScroll = (event: Event): void => {
    if (event.target === document) scrolledMs = event.timeStamp;
  };
  window.addEventListener("scroll", onScroll, { capture: true, passive: true });
  return {
    isPassing: (atMs) => {
      const isNew = atMs - wheelMs > PAGE_SCROLL_MS;
      wheelMs = atMs;
      if (isNew) passing = atMs - scrolledMs < PAGE_SCROLL_MS;
      return passing;
    },
    dispose: () => {
      window.removeEventListener("scroll", onScroll, { capture: true });
    },
  };
}

/** 把原生事件接到控制器上；坐标相对画布左上角。返回解绑函数。 */
export function bindStageEvents(host: HTMLElement, controller: StageController): () => void {
  const local = (event: MouseEvent): { x: number; y: number } => {
    const box = host.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };
  const guard = createScrollGuard();
  const onWheel = (event: WheelEvent): void => {
    const { deltaX, deltaY, deltaMode, shiftKey, timeStamp: atMs } = event;
    const input = { ...local(event), deltaX, deltaY, deltaMode, shiftKey, atMs, isPageScroll: guard.isPassing(atMs) };
    if (controller.wheel(input)) event.preventDefault();
  };
  const onDown = (event: PointerEvent): void => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const { x, y } = local(event);
    // 拖出画布边缘仍然收得到移动事件。测试环境没有这个方法。
    if (typeof host.setPointerCapture === "function") host.setPointerCapture(event.pointerId);
    controller.pointerDown(event.pointerId, x, y);
  };
  const onMove = (event: PointerEvent): void => {
    const { x, y } = local(event);
    controller.pointerMove(event.pointerId, x, y);
  };
  const onUp = (event: PointerEvent): void => {
    controller.pointerUp(event.pointerId);
  };
  const onCancel = (event: PointerEvent): void => {
    controller.pointerCancel(event.pointerId);
  };
  const onLeave = (event: PointerEvent): void => {
    // 触屏抬手也会触发 leave：保留光标，好让明细留在屏幕上。
    if (event.pointerType !== "touch") controller.leave();
  };
  host.addEventListener("wheel", onWheel, { passive: false });
  host.addEventListener("pointerdown", onDown);
  host.addEventListener("pointermove", onMove);
  host.addEventListener("pointerup", onUp);
  host.addEventListener("pointercancel", onCancel);
  host.addEventListener("pointerleave", onLeave);
  host.addEventListener("dblclick", controller.reset);
  return () => {
    guard.dispose();
    host.removeEventListener("wheel", onWheel);
    host.removeEventListener("pointerdown", onDown);
    host.removeEventListener("pointermove", onMove);
    host.removeEventListener("pointerup", onUp);
    host.removeEventListener("pointercancel", onCancel);
    host.removeEventListener("pointerleave", onLeave);
    host.removeEventListener("dblclick", controller.reset);
  };
}

/** 画布元素的回调 ref：挂上时绑定事件，卸下时解绑（滚轮必须用非被动监听，React 的 onWheel 做不到）。 */
export function useStageEvents(controller: StageController) {
  return useCallback(
    (host: HTMLElement | null) => (host === null ? undefined : bindStageEvents(host, controller)),
    [controller],
  );
}

export function useStageKeys(controller: StageController) {
  return (event: KeyboardEvent<HTMLElement>): void => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (controller.key(event.key, event.shiftKey)) event.preventDefault();
  };
}
