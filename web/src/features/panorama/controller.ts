import type { PanoramaView } from "../../contract/index.ts";
import type { Store } from "../../lib/store.ts";
import { PANORAMA_CONFIG } from "./config.ts";
import { regionAt } from "./geometry/layout.ts";
import type { StageLayout } from "./geometry/layout.ts";
import { clamp, xToCol, yToPrice } from "./geometry/scale.ts";
import type { Span } from "./geometry/scale.ts";
import {
  initialViewport,
  isDefaultViewport,
  panPrice,
  panTime,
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
import type { Cursor, CursorMove } from "./model/cursor.ts";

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

export interface FrameTimer {
  readonly request: (callback: () => void) => number;
  readonly cancel: (id: number) => void;
}

export interface WheelInput {
  readonly x: number;
  readonly y: number;
  readonly deltaX: number;
  readonly deltaY: number;
  /** 0 像素、1 行、2 页（与 WheelEvent.deltaMode 相同）。 */
  readonly deltaMode: number;
  readonly shiftKey: boolean;
}

export interface StageController {
  /** 画布几何变了（尺寸、视图、新数据）就更新；尚未就绪为 null。 */
  readonly setGeometry: (geometry: StageGeometry | null) => void;
  /** 返回 true 表示已处理，调用方应阻止页面滚动。 */
  readonly wheel: (input: WheelInput) => boolean;
  readonly pointerDown: (id: number, x: number, y: number) => void;
  readonly pointerMove: (id: number, x: number, y: number) => void;
  readonly pointerUp: (id: number) => void;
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

export interface ControllerDeps {
  readonly viewport: Store<Viewport | null>;
  readonly cursor: Store<Cursor | null>;
  readonly frame: FrameTimer;
}

interface Point {
  readonly x: number;
  readonly y: number;
}

/** 正在进行的手势：在价格轴上按下是拉伸，其余是平移；两根手指是捏合。 */
interface Gesture {
  readonly kind: "pan" | "stretch";
  readonly points: ReadonlyMap<number, Point>;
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

/** 草稿 + 按帧提交：读到的永远是最新草稿，写入每帧只落库一次。 */
function createDraft(deps: ControllerDeps) {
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

type Draft = ReturnType<typeof createDraft>;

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
  return panned(scene, after.x - before.x, after.y - before.y);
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
      gesture = { kind, points: new Map(gesture?.points).set(id, { x, y }) };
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
      gesture = points.size === 0 ? null : { ...gesture, points };
    },
  };
}

export function createStageController(deps: ControllerDeps): StageController {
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
  return {
    setGeometry: (next) => {
      geometry = next;
      if (next === null) return;
      const before = draft.cursor();
      const after = grid === null ? before : rebaseCursor(before, grid, next.view);
      grid = next.view;
      if (after !== before) draft.replaceCursor(after);
    },
    wheel: (input) => {
      const current = scene();
      if (current === null) return false;
      const next = wheelViewport(current, input);
      if (next !== current.viewport) draft.setViewport(next);
      // 已经缩到全部列、还在往外滚：放行，让页面正常滚动。
      return next !== current.viewport || !isDefaultViewport(current.viewport);
    },
    pointerDown: pointer.down,
    pointerMove: pointer.move,
    pointerUp: pointer.up,
    leave: () => {
      draft.setCursor(null);
    },
    key: (key, shift) => {
      const current = scene();
      return current !== null && applyKey(draft, current, key, shift);
    },
    zoom: (factor) => {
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
