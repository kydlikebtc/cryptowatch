/** 说明与触发处、与屏幕边缘的距离（像素）。 */
const GAP_PX = 6;
const EDGE_PX = 8;

interface Box {
  readonly left: number;
  readonly top: number;
  readonly bottom: number;
}

interface Size {
  readonly width: number;
  readonly height: number;
}

/** 说明放在哪里：默认在触发处下方、左边对齐；下面放不下就放上面；左右都不出屏幕。 */
export function placeTip(anchor: Box, tip: Size, viewport: Size): { readonly left: number; readonly top: number } {
  const left = Math.max(EDGE_PX, Math.min(anchor.left, viewport.width - tip.width - EDGE_PX));
  const below = anchor.bottom + GAP_PX;
  const above = anchor.top - GAP_PX - tip.height;
  const fitsBelow = below + tip.height <= viewport.height - EDGE_PX;
  return { left, top: fitsBelow || above < EDGE_PX ? below : above };
}
