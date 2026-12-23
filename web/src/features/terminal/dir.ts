import type { Dir3 } from "../../contract/index.ts";
import type { Tone } from "../../lib/format.ts";

/**
 * 方向的统一写法。契约里 1 = 偏多 / 向上，-1 = 偏空 / 向下，0 = 无方向。
 * 记号与颜色成对出现（▲ 绿、▼ 红、◆ 灰），不单靠颜色区分。
 */

/** bias：对行情的倾向（偏多 / 偏空）；move：价格实际走的方向（向上 / 向下）。 */
export type DirWording = "bias" | "move";

interface DirStyle {
  readonly glyph: string;
  readonly tone: Tone;
  readonly bias: string;
  readonly move: string;
}

const STYLES: Readonly<Record<"up" | "down" | "none", DirStyle>> = {
  up: { glyph: "▲", tone: "up", bias: "偏多", move: "向上" },
  down: { glyph: "▼", tone: "down", bias: "偏空", move: "向下" },
  none: { glyph: "◆", tone: "flat", bias: "无方向", move: "无方向" },
};

export function dirStyle(dir: Dir3): DirStyle {
  if (dir === 1) return STYLES.up;
  if (dir === -1) return STYLES.down;
  return STYLES.none;
}

export function dirText(dir: Dir3, wording: DirWording): string {
  return dirStyle(dir)[wording];
}
