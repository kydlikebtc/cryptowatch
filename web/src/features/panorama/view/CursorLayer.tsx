import { useMemo } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { crosshairOf, tipBox } from "../geometry/crosshair.ts";
import type { Crosshair } from "../geometry/crosshair.ts";
import type { StageLayout } from "../geometry/layout.ts";
import { colToMs } from "../geometry/viewport.ts";
import type { Cursor } from "../model/cursor.ts";
import { detailText } from "../model/describe.ts";
import type { DetailSection } from "../model/describe.ts";
import { useCursorDetail } from "./useCursorDetail.ts";
import type { CursorDataProps } from "./useCursorDetail.ts";
import { useLiveCandle } from "./useLiveCandle.ts";

/** 价格标签底框高度的一半。 */
const LABEL_HALF_H = 9;

const BASIS_TEXT = { measured: "实测", inferred: "推断 / 模型" } as const;

function Guides({ cross, cursor, layout, view }: { cross: Crosshair; cursor: Cursor; layout: StageLayout; view: PanoramaView }) {
  const { time, prices } = cross;
  return (
    <>
      {time === null || cursor.col === null ? null : (
        <>
          <line className="pano-cross" x1={time.x} x2={time.x} y1={time.y1} y2={time.y2} />
          <rect
            className="pano-cross__bg"
            x={time.labelX - time.labelHalf}
            y={layout.time.y + 2}
            width={time.labelHalf * 2}
            height={layout.time.height - 3}
          />
          <text className="pano-cross__text" x={time.labelX} y={layout.time.y + layout.time.height * 0.68} textAnchor="middle">
            {fmtDateTime(colToMs(cursor.col, view))}
          </text>
        </>
      )}
      {prices.map((guide) => (
        <g key={guide.y}>
          <line className="pano-cross" x1={guide.x1} x2={guide.x2} y1={guide.y} y2={guide.y} />
          <rect
            className="pano-cross__bg"
            x={guide.axisX + 1}
            y={guide.y - LABEL_HALF_H}
            width={layout.axis.width - 2}
            height={LABEL_HALF_H * 2}
          />
          <text className="pano-cross__text" x={guide.axisX + 6} y={guide.y} dominantBaseline="middle">
            {fmtLevel(Math.round(cursor.price ?? 0))}
          </text>
        </g>
      ))}
    </>
  );
}

function DetailSections({ sections }: { readonly sections: readonly DetailSection[] }) {
  return (
    <>
      {sections.map((section, order) => (
        <div key={`${order}:${section.title}`} className="pano-tip__sec">
          <div className="pano-tip__head">
            <strong>{section.title}</strong>
            {section.basis === null ? null : (
              <span className={`pano-basis pano-basis--${section.basis}`}>{BASIS_TEXT[section.basis]}</span>
            )}
          </div>
          <dl className="pano-tip__kv">
            {section.rows.map(([label, value], index) => (
              <div key={`${index}:${label}`}>
                <dt>{label}</dt>
                <dd className="num">{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      ))}
    </>
  );
}

/** 十字光标与明细框。单独订阅光标，移动时画布与其余 SVG 都不重绘。 */
export function CursorLayer(props: CursorDataProps) {
  const { scene, stage, view, asOfMs } = props;
  const { layout, window, domain } = scene;
  const { cursor, sections } = useCursorDetail(props, useLiveCandle(stage, view, asOfMs));
  const cross = useMemo(
    () => (cursor === null || domain === null ? null : crosshairOf(cursor, layout, window, domain)),
    [cursor, domain, layout, window],
  );
  if (cursor === null || cross === null) return null;
  const box = tipBox(cursor, layout, window);
  return (
    <g className="pano-cursor" aria-hidden="true" data-testid="pano-cursor">
      <Guides cross={cross} cursor={cursor} layout={layout} view={view} />
      {sections.length === 0 ? null : (
        <foreignObject x={box.x} y={box.y} width={box.width} height={layout.height - box.y - PANORAMA_CONFIG.tip.inset}>
          <div className="pano-tip" data-testid="pano-tip">
            <DetailSections sections={sections} />
          </div>
        </foreignObject>
      )}
    </g>
  );
}

/** 键盘移动光标时给读屏播报明细；鼠标移动不播，未收盘的列也只念快照里的数，不跟着实时价反复播。 */
export function CursorAnnouncer(props: CursorDataProps) {
  const { cursor, sections } = useCursorDetail(props, props.view.live_candle);
  return (
    <p className="sr-only" aria-live="polite" data-testid="pano-live">
      {cursor?.source === "keyboard" ? detailText(sections) : ""}
    </p>
  );
}
