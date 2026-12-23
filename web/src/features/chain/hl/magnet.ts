import type { Dir3, LiqMagnet } from "../../../contract/index.ts";

/** 清算磁力的用词与方向：上方空头清算更重时，价格更容易被「吸」向上方。 */
export const MAGNET_TEXT: Readonly<Record<LiqMagnet["label"], string>> = {
  up: "偏向上方",
  down: "偏向下方",
  balanced: "上下均衡",
};

export const MAGNET_DIR: Readonly<Record<LiqMagnet["label"], Dir3>> = { up: 1, down: -1, balanced: 0 };
