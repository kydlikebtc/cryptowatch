import { useCallback, useEffect, useState } from "react";
import type { KeyboardEvent } from "react";

import { createStore } from "../../../lib/store.ts";
import type { Store } from "../../../lib/store.ts";
import { createStageController } from "../controller.ts";
import type { StageController } from "../controller.ts";
import type { Viewport } from "../geometry/viewport.ts";
import type { Cursor } from "../model/cursor.ts";
import type { DrawnHeat } from "../model/heat.ts";

/** 一张全景图的交互状态：视口与光标各一个 store，光标移动不会让画布重绘。 */
export interface StageHandle {
  readonly viewport: Store<Viewport | null>;
  readonly cursor: Store<Cursor | null>;
  readonly controller: StageController;
  /** 画布上实际画出来的热图（过密时已合并）；图例在画布外面，靠它拿到同一个满色基准。 */
  readonly drawn: Store<DrawnHeat | null>;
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
  return { viewport, cursor, controller: createStageController({ viewport, cursor, frame }), drawn };
}

export function useStage(): StageHandle {
  const [handle] = useState(createHandle);
  useEffect(() => () => {
    handle.controller.dispose();
  }, [handle]);
  return handle;
}

/** 把原生事件接到控制器上；坐标相对画布左上角。返回解绑函数。 */
export function bindStageEvents(host: HTMLElement, controller: StageController): () => void {
  const local = (event: MouseEvent): { x: number; y: number } => {
    const box = host.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };
  const onWheel = (event: WheelEvent): void => {
    const { deltaX, deltaY, deltaMode, shiftKey } = event;
    if (controller.wheel({ ...local(event), deltaX, deltaY, deltaMode, shiftKey })) event.preventDefault();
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
  const onLeave = (event: PointerEvent): void => {
    // 触屏抬手也会触发 leave：保留光标，好让明细留在屏幕上。
    if (event.pointerType !== "touch") controller.leave();
  };
  const onDoubleClick = (): void => {
    controller.reset();
  };
  host.addEventListener("wheel", onWheel, { passive: false });
  host.addEventListener("pointerdown", onDown);
  host.addEventListener("pointermove", onMove);
  host.addEventListener("pointerup", onUp);
  host.addEventListener("pointercancel", onUp);
  host.addEventListener("pointerleave", onLeave);
  host.addEventListener("dblclick", onDoubleClick);
  return () => {
    host.removeEventListener("wheel", onWheel);
    host.removeEventListener("pointerdown", onDown);
    host.removeEventListener("pointermove", onMove);
    host.removeEventListener("pointerup", onUp);
    host.removeEventListener("pointercancel", onUp);
    host.removeEventListener("pointerleave", onLeave);
    host.removeEventListener("dblclick", onDoubleClick);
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
