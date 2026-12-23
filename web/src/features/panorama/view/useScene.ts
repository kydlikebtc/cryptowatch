import { useLayoutEffect, useMemo, useSyncExternalStore } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { useDevicePixelRatio, useThemeEnv } from "../environment.ts";
import { computeLayout } from "../geometry/layout.ts";
import type { StageLayout } from "../geometry/layout.ts";
import type { Span } from "../geometry/scale.ts";
import { priceDomain, rebaseViewport, windowOf } from "../geometry/viewport.ts";
import type { Palette } from "../paint/palette.ts";
import type { PanoramaPrefs } from "../prefs.ts";
import type { StageHandle } from "./useStage.ts";

/** 画一帧需要的全部几何：分区、可见列、价格范围，以及当前主题的颜色。 */
export interface Scene {
  readonly layout: StageLayout;
  readonly window: Span;
  /** 没有 K 线时没有价格轴，画布上只显示说明。 */
  readonly domain: Span | null;
  readonly palette: Palette;
  readonly dpr: number;
}

/** 数值没变就沿用同一个对象，让依赖它的图层不必重画。 */
function useSpan(span: Span | null): Span | null {
  const lo = span?.lo ?? null;
  const hi = span?.hi ?? null;
  return useMemo(() => (lo === null || hi === null ? null : { lo, hi }), [lo, hi]);
}

export interface SceneInput {
  readonly width: number;
  readonly view: PanoramaView;
  readonly prefs: PanoramaPrefs;
  readonly stage: StageHandle;
}

export function useScene({ width, view, prefs, stage }: SceneInput): Scene {
  const { palette, scale } = useThemeEnv();
  const dpr = useDevicePixelRatio();
  const { liq, pos, lanes } = prefs.layers;
  const layout = useMemo(
    () => computeLayout({ width, scale, show: { liq, pos, lanes } }),
    [width, scale, liq, pos, lanes],
  );
  const stored = useSyncExternalStore(stage.viewport.subscribe, stage.viewport.getState);
  const viewport = useMemo(() => rebaseViewport(stored, view), [stored, view]);
  const visible = windowOf(viewport);
  const window = useMemo(() => ({ lo: visible.lo, hi: visible.hi }), [visible.lo, visible.hi]);
  const domain = useSpan(useMemo(() => priceDomain(viewport, view), [viewport, view]));
  const { controller } = stage;
  useLayoutEffect(() => {
    controller.setGeometry({ layout, view });
    return () => {
      controller.setGeometry(null);
    };
  }, [controller, layout, view]);
  return useMemo(() => ({ layout, window, domain, palette, dpr }), [layout, window, domain, palette, dpr]);
}
