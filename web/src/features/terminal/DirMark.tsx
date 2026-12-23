import type { Dir3 } from "../../contract/index.ts";
import { dirStyle } from "./dir.ts";
import type { DirWording } from "./dir.ts";

export interface DirMarkProps {
  readonly dir: Dir3;
  /** 记号后面跟的文字用哪种说法；不传只画记号（文字由调用方另行给出）。 */
  readonly wording?: DirWording;
}

/** 方向记号：▲ / ▼ / ◆，可带文字。只画记号时对读屏隐藏，避免和旁边的文字重复。 */
export function DirMark({ dir, wording }: DirMarkProps) {
  const style = dirStyle(dir);
  if (wording === undefined) {
    return (
      <span className={`dirmark tone-${style.tone}`} aria-hidden="true">
        {style.glyph}
      </span>
    );
  }
  return (
    <span className={`dirmark tone-${style.tone}`}>
      <span aria-hidden="true">{style.glyph}</span> {style[wording]}
    </span>
  );
}
