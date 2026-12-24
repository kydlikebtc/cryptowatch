import { memo } from "react";

import type { HlEntryStats } from "../../../contract/index.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { entryLines } from "../model/entry.ts";

export interface EntryLinesProps {
  readonly stats: HlEntryStats | null;
  readonly domain: Span | null;
  readonly main: Rect;
}

/** 标签离主画布右缘多远。 */
const LABEL_INSET = 6;

/** 被追踪地址的多 / 空加仓均价线（SVG）。实测，用实线；口径与完整读数写在图例里。 */
export const EntryLines = memo(function EntryLines({ stats, domain, main }: EntryLinesProps) {
  if (domain === null) return null;
  const right = main.x + main.width;
  return (
    <g aria-hidden="true">
      {entryLines(stats, domain, main).map((line) => (
        <g key={line.side} className={`pano-entry pano-entry--${line.side}`} data-testid="pano-entry">
          <line className="pano-entry__line" x1={main.x} x2={right} y1={line.y} y2={line.y} />
          <text className="pano-lbl" x={right - LABEL_INSET} y={line.labelY} textAnchor="end">
            {line.text}
          </text>
        </g>
      ))}
    </g>
  );
});
