import { memo, useMemo } from "react";

import type { PanoramaView, RangeBlock } from "../../../contract/index.ts";
import { placeBoxes, rangeBoxes } from "../model/rangeBox.ts";
import type { RangeBoxMode } from "../model/rangeBox.ts";
import type { Scene } from "./useScene.ts";

export interface RangeBoxesProps {
  readonly block: RangeBlock | null;
  readonly mode: RangeBoxMode;
  readonly scene: Scene;
  readonly view: PanoramaView;
}

/** 1H / 4H 动态箱体框（SVG）：半透明矩形，当前的用实线、已破位的上一个用虚线。 */
export const RangeBoxes = memo(function RangeBoxes({ block, mode, scene, view }: RangeBoxesProps) {
  const { layout, window, domain } = scene;
  const placed = useMemo(
    () => (domain === null ? [] : placeBoxes({ boxes: rangeBoxes(block, mode), domain, window, rect: layout.main, view })),
    [block, mode, domain, window, layout, view],
  );
  return (
    <g aria-hidden="true">
      {placed.map(({ key, box, edges, label, ...area }) => (
        <g key={key} className={`pano-box pano-box--${box.frame}${box.broken ? " pano-box--broken" : ""}`} data-testid="pano-box">
          <rect className="pano-box__fill" {...area} />
          {edges.map(([x1, y1, x2, y2]) => (
            <line key={`${x1}:${y1}:${x2}:${y2}`} className="pano-box__edge" x1={x1} y1={y1} x2={x2} y2={y2} />
          ))}
          {label === null ? null : (
            <text className="pano-lbl" x={label.x} y={label.y}>
              {label.text}
            </text>
          )}
        </g>
      ))}
    </g>
  );
});
