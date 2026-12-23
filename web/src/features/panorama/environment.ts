import { useCallback, useState, useSyncExternalStore } from "react";

import { PANORAMA_CONFIG } from "./config.ts";
import { readPalette } from "./paint/palette.ts";
import type { Palette } from "./paint/palette.ts";

/** 画布依赖的浏览器环境：容器宽度、设备像素比、主题色与字号档位。 */

export interface ThemeEnv {
  readonly palette: Palette;
  /** 当前根字号相对默认档的倍数。 */
  readonly scale: number;
}

/** 主题与字号档位写在 <html> 的 data 属性上，属性变了才重新读样式。 */
export function createThemeSource(root: HTMLElement) {
  const keyOf = (): string => `${root.dataset["theme"] ?? ""}|${root.dataset["scale"] ?? ""}`;
  const read = (): ThemeEnv => {
    const style = getComputedStyle(root);
    const px = Number.parseFloat(style.fontSize);
    return { palette: readPalette(style), scale: Number.isFinite(px) ? px / PANORAMA_CONFIG.baseFontPx : 1 };
  };
  let cached: { readonly key: string; readonly env: ThemeEnv } | null = null;
  return {
    getSnapshot: (): ThemeEnv => {
      const key = keyOf();
      if (cached?.key !== key) cached = { key, env: read() };
      return cached.env;
    },
    subscribe: (listener: () => void): (() => void) => {
      const observer = new MutationObserver(listener);
      observer.observe(root, { attributes: true, attributeFilter: ["data-theme", "data-scale"] });
      return () => {
        observer.disconnect();
      };
    },
  };
}

export function useThemeEnv(): ThemeEnv {
  const [source] = useState(() => createThemeSource(document.documentElement));
  return useSyncExternalStore(source.subscribe, source.getSnapshot);
}

function currentDpr(): number {
  const dpr = window.devicePixelRatio;
  return Number.isFinite(dpr) && dpr > 0 ? Math.min(dpr, PANORAMA_CONFIG.maxDpr) : 1;
}

/** 浏览器缩放会触发 resize；窗口挪到另一块屏幕只改分辨率，要靠媒体查询，且每次变化后要按新值重新登记。 */
function subscribeDpr(listener: () => void): () => void {
  let query: MediaQueryList | null = null;
  const onChange = (): void => {
    watch();
    listener();
  };
  const watch = (): void => {
    query?.removeEventListener("change", onChange);
    query = typeof window.matchMedia === "function" ? window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`) : null;
    query?.addEventListener("change", onChange);
  };
  watch();
  window.addEventListener("resize", listener);
  return () => {
    query?.removeEventListener("change", onChange);
    window.removeEventListener("resize", listener);
  };
}

export function useDevicePixelRatio(): number {
  return useSyncExternalStore(subscribeDpr, currentDpr);
}

/** 容器宽度（取整）；挂载前为 null。拿不到真实宽度的环境用兜底宽度。 */
export function useHostWidth(): { readonly width: number | null; readonly attach: (host: HTMLElement | null) => (() => void) | undefined } {
  const [width, setWidth] = useState<number | null>(null);
  const attach = useCallback((host: HTMLElement | null) => {
    if (host === null) return undefined;
    const update = (): void => {
      setWidth(Math.floor(host.clientWidth) || PANORAMA_CONFIG.fallbackWidth);
    };
    update();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(update);
    observer.observe(host);
    return () => {
      observer.disconnect();
    };
  }, []);
  return { width, attach };
}
