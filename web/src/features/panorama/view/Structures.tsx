import { memo } from "react";

import { fmtLevel } from "../../../lib/formatMarket.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import type { Rect } from "../geometry/scale.ts";
import { markerPath } from "../model/structures.ts";
import type { PlacedLine, PlacedMarker } from "../model/structures.ts";

/** 结构线与已发生标记（SVG）。估算类别：线用虚线、标记用空心。 */
export interface StructuresProps {
  readonly main: Rect;
  readonly lines: readonly PlacedLine[];
  readonly markers: readonly PlacedMarker[];
}

function LineMark({ line, main }: { readonly line: PlacedLine; readonly main: Rect }) {
  const { category, item, y, labelled } = line;
  const style = `pano-line pano-line--${item.strength}${category.estimate ? " pano-line--est" : ""} pano-cat--${category.index % 8}`;
  return (
    <g data-testid="pano-line">
      <line className={style} x1={main.x} x2={main.x + main.width} y1={y} y2={y} />
      {labelled ? (
        <text className="pano-lbl" x={main.x + 5} y={y - 3}>
          {item.label} {fmtLevel(item.price)}
        </text>
      ) : null}
    </g>
  );
}

export const Structures = memo(function Structures({ main, lines, markers }: StructuresProps) {
  const { markerR } = PANORAMA_CONFIG.marks;
  return (
    <g aria-hidden="true">
      {lines.map((line) => (
        <LineMark key={line.key} line={line} main={main} />
      ))}
      {markers.map((marker) => (
        <path
          key={marker.key}
          data-testid="pano-marker"
          className={`pano-mark${marker.category.estimate ? " pano-mark--est" : ""} pano-cat--${marker.category.index % 8}`}
          d={markerPath(marker.dir, markerR)}
          transform={`translate(${marker.x.toFixed(1)},${marker.y.toFixed(1)})`}
        />
      ))}
    </g>
  );
});
