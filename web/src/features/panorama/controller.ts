import type { PanoramaView, PanoramaViewId } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import { PANORAMA_CONFIG } from "./config.ts";
import { createDraft } from "./draft.ts";
import type { Draft, DraftDeps } from "./draft.ts";
import { regionAt } from "./geometry/layout.ts";
import type { StageLayout } from "./geometry/layout.ts";
import { clamp, xToCol, yToPrice } from "./geometry/scale.ts";
import type { Span } from "./geometry/scale.ts";
import {
  initialViewport,
  isDefaultViewport,
  isFullyZoomedOut,
  panPrice,
  panTime,
  pinPrice,
  presetPrice,
  priceDomain,
  rebaseViewport,
  revealCol,
  stretchPrice,
  windowOf,
  zoomTime,
} from "./geometry/viewport.ts";
import type { Viewport } from "./geometry/viewport.ts";
import { cursorAt, moveCursor, rebaseCursor } from "./model/cursor.ts";
import type { CursorMove } from "./model/cursor.ts";
import { createWidenCounter, widerView } from "./widen.ts";

const log = createLogger("panorama.stage");

/**
 * 交互控制器：把滚轮、指针、键盘换算成视口与光标的变化。不依赖 React 与 DOM，便于单测。
 *
 * 高频事件先累计成草稿，每个动画帧最多提交一次：提交触发一次渲染与重绘，
 * 事件再密也不会一帧画两遍。
 */

export interface StageGeometry {
  readonly layout: StageLayout;
  readonly view: PanoramaView;
}

export interface WheelInput {
  readonly x: number;
  readonly y: number;
  readonly deltaX: number;
  readonly deltaY: number;
  /** 0 像素、1 行、2 页（与 WheelEvent.deltaMode 相同）。 */
  readonly deltaMode: number;
  readonly shiftKey: boolean;
  /** 事件时刻，只用来量两次滚动隔了多久。 */
  readonly atMs: number;
  /** 正在滚整页、指针刚好滚到图上：不算冲着图来的。 */
  readonly isPageScroll: boolean;
}

export interface StageController {
  /** 画布几何变了（尺寸、视图、新数据）就更新；尚未就绪为 null。 */
  readonly setGeometry: (geometry: StageGeometry | null) => void;
  /** 登记「换到更长周期」的处理；没登记时缩到头就把滚动交还给页面。 */
  readonly setWiden: (handler: (id: PanoramaViewId) => void) => void;
  /** 返回 true 表示已处理，调用方应阻止页面滚动。 */
  readonly wheel: (input: WheelInput) => boolean;
  readonly pointerDown: (id: number, x: number, y: number) => void;
  readonly pointerMove: (id: number, x: number, y: number) => void;
  readonly pointerUp: (id: number) => void;
  /** 浏览器收走了这个手势（触屏上下滑被当成滚页面）：退回按下之前的视口。 */
  readonly pointerCancel: (id: number) => void;
  /** 指针离开画布：收起十字光标。 */
  readonly leave: () => void;
  /** 返回 true 表示已处理。 */
  readonly key: (key: string, shift: boolean) => boolean;
  /** 以窗口中点缩放（按钮用）。 */
  readonly zoom: (factor: number) => void;
  /** 价格轴改成以 center 为中心 ±pct%；pct 为 null 时恢复自适应。 */
  readonly priceRange: (center: number, pct: number | null) => void;
  readonly reset: () => void;
  readonly dispose: () => void;
}

interface Point {
  readonly x: number;
  readonly y: number;
}

/** 正在进行的手势：在价格轴上按下是拉伸，其余是平移；两根手指是捏合。 */
interface Gesture {
  readonly kind: "pan" | "stretch";
  readonly points: ReadonlyMap<number, Point>;
  /** 单指拖动从哪里算起：自适应时要上下拖够距离才转手动。 */
  readonly origin: Point;
  /** 按下之前的视口。 */
  readonly initial: Viewport;
}

const ARROWS: Readonly<Record<string, CursorMove>> = {
  ArrowLeft: "left",
  ArrowRight: "right",
  ArrowUp: "up",
  ArrowDown: "down",
};

/** 一格滚轮折算成像素：有的浏览器按行或按页上报。 */
export function wheelPixels(delta: number, mode: number): number {
  const { wheelLinePx, wheelPagePx } = PANORAMA_CONFIG.zoom;
  if (mode === 1) return delta * wheelLinePx;
  if (mode === 2) return delta * wheelPagePx;
  return delta;
}

/** 滚轮位移 → 缩放倍数：向上（负值）放大；单次有上限，触控板与鼠标手感接近。 */
export function wheelFactor(deltaPx: number): number {
  const { wheelPerPx, wheelMaxFactor } = PANORAMA_CONFIG.zoom;
  return clamp(Math.exp(-deltaPx * wheelPerPx), 1 / wheelMaxFactor, wheelMaxFactor);
}

/** 两指间距（只看横向时会在竖直排列时失灵，用直线距离）。 */
function spread(points: ReadonlyMap<number, Point>): { distance: number; center: Point } | null {
  const [a, b] = [...points.values()];
  if (a === undefined || b === undefined) return null;
  return {
    distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
    center: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
  };
}

interface Scene extends StageGeometry {
  readonly viewport: Viewport;
  readonly window: Span;
  /** 没有 K 线、也没有手动范围时没有价格轴。 */
  readonly domain: Span | null;
}

function sceneOf(draft: Draft, geometry: StageGeometry): Scene {
  const viewport = rebaseViewport(draft.viewport(), geometry.view);
  return { ...geometry, viewport, window: windowOf(viewport), domain: priceDomain(viewport, geometry.view) };
}

/** 自适应时，这次拖动算不算在上下拖：拖够了距离，而且不是横着拖。 */
function isVerticalDrag(from: Point, to: Point): boolean {
  const { pinDragPx, pinDragSlope } = PANORAMA_CONFIG.price;
  const dy = Math.abs(to.y - from.y);
  return dy >= pinDragPx && dy >= Math.abs(to.x - from.x) * pinDragSlope;
}

/**
 * 单指 / 鼠标拖动。价格轴自适应时，第一次上下拖动先以当前范围转成手动，再从按下的位置算起平移，
 * 手指按住的价位因此一直跟着手指走。
 */
function dragged(scene: Scene, origin: Point, before: Point, after: Point): Viewport {
  const { viewport, domain } = scene;
  if (viewport.price !== null || domain === null || !isVerticalDrag(origin, after)) {
    return panned(scene, after.x - before.x, after.y - before.y);
  }
  return panned({ ...scene, viewport: pinPrice(viewport, domain) }, after.x - before.x, after.y - origin.y);
}

/** 平移：dx 换算成列；价格轴处于手动范围时 dy 同时上下平移。 */
function panned(scene: Scene, dx: number, dy: number): Viewport {
  const { layout, viewport, window, domain } = scene;
  const moved = panTime(viewport, (-dx / layout.main.width) * (window.hi - window.lo));
  if (domain === null) return moved;
  return panPrice(moved, (dy / layout.main.height) * (domain.hi - domain.lo));
}

function stretched(scene: Scene, factor: number, y: number): Viewport {
  const { domain, viewport, layout, view } = scene;
  if (domain === null) return viewport;
  return stretchPrice(viewport, domain, factor, yToPrice(y, domain, layout.main), view.bin_usd);
}

function wheelViewport(scene: Scene, input: WheelInput): Viewport {
  const dx = wheelPixels(input.deltaX, input.deltaMode);
  const dy = wheelPixels(input.deltaY, input.deltaMode);
  if (regionAt(scene.layout, input.x, input.y) === "axis") return stretched(scene, wheelFactor(dy), input.y);
  if (input.shiftKey || Math.abs(dx) > Math.abs(dy)) return panned(scene, -(Math.abs(dx) > 0 ? dx : dy), 0);
  return zoomTime(scene.viewport, wheelFactor(dy), xToCol(input.x, scene.window, scene.layout.main));
}

/** 在画布上往外滚（缩小时间轴）；价格轴上的滚动、横向滚动与 Shift + 滚轮都不是。 */
function isZoomingOut({ layout }: Scene, input: WheelInput): boolean {
  const { deltaX, deltaY, shiftKey, x, y } = input;
  return deltaY > 0 && !shiftKey && Math.abs(deltaX) <= Math.abs(deltaY) && regionAt(layout, x, y) !== "axis";
}

function pinched(scene: Scene, before: ReadonlyMap<number, Point>, after: ReadonlyMap<number, Point>): Viewport {
  const from = spread(before);
  const to = spread(after);
  if (from === null || to === null) return scene.viewport;
  const anchor = xToCol(from.center.x, scene.window, scene.layout.main);
  const zoomed = zoomTime(scene.viewport, to.distance / from.distance, anchor);
  return panned({ ...scene, viewport: zoomed, window: windowOf(zoomed) }, to.center.x - from.center.x, 0);
}

/** 键盘：方向键移光标，Shift + 左右平移，+ / − 缩放，0 / Home 复位，Esc 收起光标。 */
function applyKey(draft: Draft, scene: Scene, key: string, shift: boolean): boolean {
  const { stepFactor, keyPanShare } = PANORAMA_CONFIG.zoom;
  const { viewport, window, layout, view } = scene;
  const cursor = draft.cursor();
  const move = ARROWS[key];
  if (move !== undefined && shift && (move === "left" || move === "right")) {
    const step = (window.hi - window.lo) * keyPanShare;
    draft.setViewport(panTime(viewport, move === "left" ? -step : step));
    return true;
  }
  if (move !== undefined) {
    if (scene.domain === null) return false;
    const next = moveCursor(cursor, move, { layout, window, domain: scene.domain }, view);
    draft.setCursor(next);
    if (next.col !== null) draft.setViewport(revealCol(viewport, next.col));
    return true;
  }
  if (key === "+" || key === "=" || key === "-" || key === "_") {
    const anchor = cursor?.col ?? (window.lo + window.hi) / 2;
    const factor = key === "+" || key === "=" ? stepFactor : 1 / stepFactor;
    draft.setViewport(zoomTime(viewport, factor, anchor));
    return true;
  }
  if (key === "0" || key === "Home") {
    draft.setViewport(initialViewport(view));
    return true;
  }
  if (key === "Escape" && cursor !== null) {
    draft.setCursor(null);
    return true;
  }
  return false;
}

function moveGesture(scene: Scene, gesture: Gesture, points: ReadonlyMap<number, Point>, id: number): Viewport {
  const before = gesture.points.get(id);
  const after = points.get(id);
  if (before === undefined || after === undefined) return scene.viewport;
  if (points.size >= 2) return pinched(scene, gesture.points, points);
  if (gesture.kind === "stretch") {
    const factor = Math.exp((before.y - after.y) * PANORAMA_CONFIG.price.dragPerPx);
    const { main } = scene.layout;
    return stretched(scene, factor, main.y + main.height / 2);
  }
  return dragged(scene, gesture.origin, before, after);
}

/** 指针手势：没有按下时移动光标，按下后平移 / 拉伸 / 捏合。 */
function createPointer(draft: Draft, scene: () => Scene | null) {
  let gesture: Gesture | null = null;
  const hover = (current: Scene, x: number, y: number): void => {
    if (current.domain === null) return;
    draft.setCursor(cursorAt(x, y, { ...current, domain: current.domain }, current.view));
  };
  return {
    down: (id: number, x: number, y: number): void => {
      const current = scene();
      if (current === null) return;
      const region = regionAt(current.layout, x, y);
      const kind = gesture?.kind ?? (region === "axis" ? "stretch" : "pan");
      const points = new Map(gesture?.points).set(id, { x, y });
      gesture = { kind, points, origin: gesture?.origin ?? { x, y }, initial: gesture?.initial ?? current.viewport };
      hover(current, x, y);
    },
    move: (id: number, x: number, y: number): void => {
      const current = scene();
      if (current === null) return;
      if (gesture?.points.has(id) === true) {
        const points = new Map(gesture.points).set(id, { x, y });
        const next = moveGesture(current, gesture, points, id);
        gesture = { ...gesture, points };
        if (next !== current.viewport) draft.setViewport(next);
      }
      hover(scene() ?? current, x, y);
    },
    up: (id: number): void => {
      if (gesture === null) return;
      const points = new Map(gesture.points);
      points.delete(id);
      // 松开一指后从剩下那指现在的位置重新算：两指期间走过的距离不是在上下拖。
      const [rest] = points.values();
      gesture = rest === undefined ? null : { ...gesture, points, origin: rest };
    },
    /** 收走之前已经送来的几下移动不算数，否则手机上滑过图去看下面的卡片，价格轴就被锁成了手动。 */
    cancel: (id: number): void => {
      if (gesture?.points.has(id) !== true) return;
      const { initial } = gesture;
      gesture = null;
      if (scene() !== null) draft.setViewport(initial);
    },
  };
}

/** 滚轮：缩放、平移、拉伸价格轴；缩到头还连着往外滚时换到更长的周期。 */
function createWheel(draft: Draft, scene: () => Scene | null) {
  const counter = createWidenCounter();
  let onWiden: ((id: PanoramaViewId) => void) | null = null;
  /** 已经缩到头还在往外滚。返回 true 表示这次滚动归图，页面不动。 */
  const pushOut = ({ view, viewport }: Scene, input: WheelInput): boolean => {
    const next = widerView(view.id);
    if (onWiden === null || next === null || input.isPageScroll) return !isDefaultViewport(viewport);
    if (counter.push(wheelPixels(input.deltaY, input.deltaMode), input.atMs) === "switch") {
      log.info("view.widened", { from: view.id, to: next });
      onWiden(next);
    }
    return true;
  };
  return {
    setWiden: (handler: (id: PanoramaViewId) => void): void => {
      onWiden = handler;
    },
    /** 期间有别的操作：连滚次数重新数。 */
    restart: counter.reset,
    push: (input: WheelInput): boolean => {
      const current = scene();
      if (current === null) return false;
      if (isZoomingOut(current, input) && isFullyZoomedOut(current.viewport)) return pushOut(current, input);
      counter.reset();
      const next = wheelViewport(current, input);
      if (next !== current.viewport) draft.setViewport(next);
      // 滚了却什么也没变（例如横向滚动已经到头）：放行，让页面正常滚动。
      return next !== current.viewport || !isDefaultViewport(current.viewport);
    },
  };
}

export function createStageController(deps: DraftDeps): StageController {
  const draft = createDraft(deps);
  let geometry: StageGeometry | null = null;
  /** 上一份网格：换数据时几何会先置空再给新的，所以单独记着。 */
  let grid: PanoramaView | null = null;
  const scene = (): Scene | null => (geometry === null ? null : sceneOf(draft, geometry));
  const withScene = (change: (current: Scene) => Viewport): void => {
    const current = scene();
    if (current !== null) draft.setViewport(change(current));
  };
  const pointer = createPointer(draft, scene);
  const wheel = createWheel(draft, scene);
  return {
    setWiden: wheel.setWiden,
    setGeometry: (next) => {
      geometry = next;
      if (next === null) return;
      const before = draft.cursor();
      const after = grid === null ? before : rebaseCursor(before, grid, next.view);
      grid = next.view;
      if (after !== before) draft.replaceCursor(after);
    },
    wheel: wheel.push,
    pointerDown: (id, x, y) => {
      wheel.restart();
      pointer.down(id, x, y);
    },
    pointerMove: pointer.move,
    pointerUp: pointer.up,
    pointerCancel: pointer.cancel,
    leave: () => {
      draft.setCursor(null);
    },
    key: (key, shift) => {
      wheel.restart();
      const current = scene();
      return current !== null && applyKey(draft, current, key, shift);
    },
    zoom: (factor) => {
      wheel.restart();
      withScene(({ viewport, window }) => zoomTime(viewport, factor, (window.lo + window.hi) / 2));
    },
    priceRange: (center, pct) => {
      withScene(({ viewport }) => (pct === null ? { ...viewport, price: null } : presetPrice(viewport, center, pct)));
    },
    reset: () => {
      withScene(({ view }) => initialViewport(view));
    },
    dispose: draft.dispose,
  };
}
