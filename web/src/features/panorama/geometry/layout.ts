import { PANORAMA_CONFIG } from "../config.ts";
import { contains } from "./scale.ts";
import type { Rect } from "./scale.ts";

/**
 * 画布分区（纯函数）。
 *
 * 宽屏：左边主画布 + 价格轴 + 右侧两条剖面泳道（共用价格轴），下方三条时间泳道（共用时间轴）。
 * 窄屏：剖面泳道改为堆叠在时间轴下面，高度独立、价格范围相同，自带一条价格轴。
 */

export type RegionId = "main" | "axis" | "liq" | "pos" | "cvd" | "oi" | "flow";

export interface StageVisibility {
  /** 右侧「清算带」。 */
  readonly liq: boolean;
  /** 右侧「持仓带」。 */
  readonly pos: boolean;
  /** 下方时间泳道（CVD、OI、强平额）。 */
  readonly lanes: boolean;
}

export interface LaneRects {
  readonly cvd: Rect;
  readonly oi: Rect;
  readonly flow: Rect;
}

export interface StageLayout {
  readonly width: number;
  readonly height: number;
  readonly narrow: boolean;
  readonly main: Rect;
  /** 主画布右侧的价格轴（可拖动拉伸）。 */
  readonly axis: Rect;
  readonly liq: Rect | null;
  readonly pos: Rect | null;
  /** 窄屏堆叠时剖面泳道自带的价格轴；宽屏与主画布共用，为 null。 */
  readonly profileAxis: Rect | null;
  readonly lanes: LaneRects | null;
  readonly time: Rect;
}

export interface LayoutInput {
  readonly width: number;
  /** 字号档位相对默认档的倍数：轴宽、行高随之缩放。 */
  readonly scale: number;
  readonly show: StageVisibility;
}

interface Metrics {
  readonly headH: number;
  readonly axisW: number;
  readonly laneH: number;
  readonly laneGap: number;
  readonly timeH: number;
  readonly profileW: number;
  readonly profileGap: number;
}

function metrics(scale: number): Metrics {
  const { headH, axisW, laneH, laneGap, timeH, profileW, profileGap } = PANORAMA_CONFIG.layout;
  const scaled = (px: number): number => Math.round(px * scale);
  return {
    headH: scaled(headH),
    axisW: scaled(axisW),
    laneH: scaled(laneH),
    laneGap,
    timeH: scaled(timeH),
    profileW: scaled(profileW),
    profileGap,
  };
}

/** 时间泳道自 top 起依次往下排；返回各自的矩形与下边缘。 */
function placeLanes(x: number, width: number, top: number, m: Metrics): { lanes: LaneRects; bottom: number } {
  const at = (index: number): Rect => ({
    x,
    y: top + m.laneGap + index * (m.laneH + m.laneGap),
    width,
    height: m.laneH,
  });
  return { lanes: { cvd: at(0), oi: at(1), flow: at(2) }, bottom: top + 3 * (m.laneH + m.laneGap) };
}

function wideLayout(input: LayoutInput, m: Metrics): StageLayout {
  const { show, width } = input;
  const profiles = [show.liq, show.pos].filter(Boolean).length;
  const mainW = Math.max(1, width - m.axisW - profiles * (m.profileW + m.profileGap));
  const main: Rect = { x: 0, y: m.headH, width: mainW, height: PANORAMA_CONFIG.layout.mainH };
  const axis: Rect = { ...main, x: mainW, width: m.axisW };
  const slot = (index: number): Rect => ({
    ...main,
    x: mainW + m.axisW + index * (m.profileW + m.profileGap) + m.profileGap,
    width: m.profileW,
  });
  const mainBottom = main.y + main.height;
  const placed = show.lanes ? placeLanes(0, mainW, mainBottom, m) : { lanes: null, bottom: mainBottom };
  return {
    width,
    height: placed.bottom + m.timeH,
    narrow: false,
    main,
    axis,
    liq: show.liq ? slot(0) : null,
    pos: show.pos ? slot(show.liq ? 1 : 0) : null,
    profileAxis: null,
    lanes: placed.lanes,
    time: { x: 0, y: placed.bottom, width: mainW, height: m.timeH },
  };
}

/** 窄屏：时间轴之下再排一段剖面泳道。 */
function narrowLayout(input: LayoutInput, m: Metrics): StageLayout {
  const { show, width } = input;
  const mainW = Math.max(1, width - m.axisW);
  const main: Rect = { x: 0, y: m.headH, width: mainW, height: PANORAMA_CONFIG.layout.narrowMainH };
  const mainBottom = main.y + main.height;
  const placed = show.lanes ? placeLanes(0, mainW, mainBottom, m) : { lanes: null, bottom: mainBottom };
  const time: Rect = { x: 0, y: placed.bottom, width: mainW, height: m.timeH };
  const timeBottom = time.y + time.height;
  const profiles = [show.liq, show.pos].filter(Boolean).length;
  const shared = { width, narrow: true, main, axis: { ...main, x: mainW, width: m.axisW }, lanes: placed.lanes, time };
  if (profiles === 0) return { ...shared, height: timeBottom, liq: null, pos: null, profileAxis: null };
  const y = timeBottom + m.headH;
  const height = PANORAMA_CONFIG.layout.stackedProfileH;
  const slotW = (mainW - (profiles - 1) * m.profileGap) / profiles;
  const slot = (index: number): Rect => ({ x: index * (slotW + m.profileGap), y, width: slotW, height });
  return {
    ...shared,
    height: y + height + 1,
    liq: show.liq ? slot(0) : null,
    pos: show.pos ? slot(show.liq ? 1 : 0) : null,
    profileAxis: { x: mainW, y, width: m.axisW, height },
  };
}

export function computeLayout(input: LayoutInput): StageLayout {
  const width = Math.max(PANORAMA_CONFIG.minWidth, Math.floor(input.width));
  const m = metrics(input.scale);
  const sized = { ...input, width };
  return width < PANORAMA_CONFIG.layout.narrowPx ? narrowLayout(sized, m) : wideLayout(sized, m);
}

/** 一条泳道左右平分成两半，中间留 gap。 */
export function halves(rect: Rect, gap: number): readonly [Rect, Rect] {
  const width = Math.max(0, (rect.width - gap) / 2);
  return [
    { ...rect, width },
    { ...rect, x: rect.x + width + gap, width },
  ];
}

/** 坐标落在哪个分区；空白处为 null。 */
export function regionAt(layout: StageLayout, x: number, y: number): RegionId | null {
  const regions: readonly (readonly [RegionId, Rect | null | undefined])[] = [
    ["main", layout.main],
    ["axis", layout.axis],
    ["liq", layout.liq],
    ["pos", layout.pos],
    ["cvd", layout.lanes?.cvd],
    ["oi", layout.lanes?.oi],
    ["flow", layout.lanes?.flow],
  ];
  const hit = regions.find(([, rect]) => rect !== null && rect !== undefined && contains(rect, x, y));
  return hit === undefined ? null : hit[0];
}

/** 该分区用的价格轴矩形；时间泳道没有价格含义，为 null。 */
export function priceRectOf(layout: StageLayout, region: RegionId | null): Rect | null {
  if (region === "main" || region === "axis") return layout.main;
  if (region === "liq") return layout.liq;
  if (region === "pos") return layout.pos;
  return null;
}
