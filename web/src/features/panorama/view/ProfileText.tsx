import { memo } from "react";

import { fmtUsdM } from "../../../lib/format.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { halves } from "../geometry/layout.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { calibrationText, liqEstMissing } from "../model/notes.ts";
import type { Overlays } from "../model/notes.ts";
import { costBandBars, liqMapBars } from "../model/profile.ts";
import type { OffView } from "../model/profile.ts";
import type { PanoramaPrefs } from "../prefs.ts";
import type { Scene } from "./useScene.ts";

/** 右侧剖面泳道的标题、口径与「视野之外还有多少」的标注（SVG）。 */

interface HeadProps {
  readonly rect: Rect;
  readonly title: string;
  readonly basis: string;
  readonly estimate?: boolean;
}

function Head({ rect, title, basis, estimate = false }: HeadProps) {
  return (
    <g>
      <rect className="pano-frame" x={rect.x + 0.5} y={rect.y + 0.5} width={Math.max(0, rect.width - 1)} height={rect.height - 1} />
      <text className="pano-ttl" x={rect.x + 2} y={rect.y - 16}>
        {title}
      </text>
      <text className={estimate ? "pano-ttl pano-ttl--est" : "pano-ttl pano-ttl--real"} x={rect.x + 2} y={rect.y - 4}>
        {basis}
      </text>
    </g>
  );
}

function OffText({ rect, off }: { readonly rect: Rect; readonly off: OffView }) {
  return (
    <>
      {off.above > 0 ? (
        <text className="pano-off" x={rect.x + 3} y={rect.y + 12}>
          ↑ {fmtUsdM(off.above)}
        </text>
      ) : null}
      {off.below > 0 ? (
        <text className="pano-off" x={rect.x + 3} y={rect.y + rect.height - 5}>
          ↓ {fmtUsdM(off.below)}
        </text>
      ) : null}
    </>
  );
}

function Missing({ rect, text }: { readonly rect: Rect; readonly text: string }) {
  return (
    <text className="pano-ttl pano-ttl--na" x={rect.x + rect.width / 2} y={rect.y + rect.height / 2} textAnchor="middle">
      {text}
    </text>
  );
}

interface LaneProps {
  readonly rect: Rect;
  readonly domain: Span;
  readonly overlays: Overlays;
}

function LiqText({ rect, domain, overlays, prefs }: LaneProps & { readonly prefs: PanoramaPrefs }) {
  const [left, right] = halves(rect, PANORAMA_CONFIG.layout.laneGap);
  const map = overlays.hl.payload?.liq_map ?? null;
  const est = overlays.liqEst.payload;
  const gap = est === null ? "暂缺" : liqEstMissing(est, prefs.liqProfile);
  return (
    <g>
      <Head rect={left} title="HL 清算" basis="实测" />
      <Head rect={right} title="清算估算" basis={`模型·${est?.calibration.status === "calibrated" ? "已校准" : "未校准"}`} estimate />
      {map === null ? <Missing rect={left} text="暂缺" /> : <OffText rect={left} off={liqMapBars(map, domain, left).off} />}
      {gap === null ? null : <Missing rect={right} text={gap} />}
      <title>{`清算估算带：${calibrationText(est)}`}</title>
    </g>
  );
}

function PositionText({ rect, domain, overlays }: LaneProps) {
  const [left, right] = halves(rect, PANORAMA_CONFIG.layout.laneGap);
  const bands = overlays.hl.payload?.cost_bands ?? null;
  const mid = Math.round(left.x + left.width / 2) + 0.5;
  return (
    <g>
      <Head rect={left} title="HL 成本带" basis="实测·空｜多" />
      <Head rect={right} title="CEX 批次" basis="估算" estimate />
      <line className="pano-grid" x1={mid} x2={mid} y1={left.y} y2={left.y + left.height} />
      {bands === null ? (
        <Missing rect={left} text="暂缺" />
      ) : (
        <OffText rect={left} off={costBandBars(bands, domain, left).off} />
      )}
      {overlays.cex.payload === null ? <Missing rect={right} text="暂缺" /> : null}
    </g>
  );
}

export interface ProfileTextProps {
  readonly scene: Scene;
  readonly overlays: Overlays;
  readonly prefs: PanoramaPrefs;
}

export const ProfileText = memo(function ProfileText({ scene, overlays, prefs }: ProfileTextProps) {
  const { layout, domain } = scene;
  if (domain === null) return null;
  return (
    <g aria-hidden="true">
      {layout.liq === null ? null : <LiqText rect={layout.liq} domain={domain} overlays={overlays} prefs={prefs} />}
      {layout.pos === null ? null : <PositionText rect={layout.pos} domain={domain} overlays={overlays} />}
    </g>
  );
});
