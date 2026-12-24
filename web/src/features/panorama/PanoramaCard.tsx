import { useCallback, useId, useMemo, useState } from "react";

import { useServices } from "../../app/servicesContext.ts";
import type { PanoramaBlock, PanoramaView, PanoramaViewId, TerminalBlockName } from "../../contract/index.ts";
import { BlockPanel } from "../terminal/BlockPanel.tsx";
import { useBlockView } from "../terminal/blockMeta.ts";
import type { BlockView } from "../terminal/blockMeta.ts";
import { useHostWidth } from "./environment.ts";
import { heatCells, heatRef } from "./model/heat.ts";
import type { HeatKind, HeatModel } from "./model/heat.ts";
import { cardNote } from "./model/notes.ts";
import type { Overlays } from "./model/notes.ts";
import { collectStructures } from "./model/structures.ts";
import type { StructureSet } from "./model/structures.ts";
import { VIEW_NAME, summarize } from "./model/summary.ts";
import { loadPanoramaPrefs, savePanoramaPrefs } from "./prefs.ts";
import type { PanoramaPrefs } from "./prefs.ts";
import { DataTable } from "./view/DataTable.tsx";
import { Legend } from "./view/Legend.tsx";
import { StageFrame } from "./view/StageFrame.tsx";
import type { StageProps } from "./view/StageFrame.tsx";
import { Toolbar } from "./view/Toolbar.tsx";
import type { UpdatePrefs } from "./view/Toolbar.tsx";
import { useStage } from "./view/useStage.ts";

import "./panorama.css";
import "./panorama-legend.css";

/** 图层与视图偏好：存在本机，下次打开保持上次的选择。 */
function usePanoramaPrefs(): { readonly prefs: PanoramaPrefs; readonly update: UpdatePrefs } {
  const { storage } = useServices();
  const [prefs, setPrefs] = useState(() => loadPanoramaPrefs(storage));
  const update = useCallback<UpdatePrefs>(
    (change) => {
      const next = change(prefs);
      setPrefs(next);
      savePanoramaPrefs(storage, next);
    },
    [prefs, storage],
  );
  return { prefs, update };
}

function overlayOf<N extends TerminalBlockName>(view: BlockView<N>) {
  return { payload: view.payload, status: view.state.status, level: view.level };
}

/** 叠加到图上的其他块。各自可能缺失或过期：缺哪一路就少画哪一路，并在图例里说明。 */
function useOverlays(): Overlays {
  return {
    hl: overlayOf(useBlockView("hl_positions")),
    liqEst: overlayOf(useBlockView("liq_est")),
    cex: overlayOf(useBlockView("cex_positions")),
    ladder: overlayOf(useBlockView("ladder")),
    chainLadder: overlayOf(useBlockView("chain_ladder")),
    range: overlayOf(useBlockView("range")),
  };
}

function useStructures({ ladder, chainLadder }: Overlays): StructureSet {
  const market = ladder.payload;
  const chain = chainLadder.payload;
  return useMemo(() => collectStructures([market, chain].filter((block) => block !== null)), [market, chain]);
}

function useHeat(view: PanoramaView, kind: HeatKind | null): HeatModel {
  return useMemo(() => {
    const cells = kind === null ? null : heatCells(view, kind);
    return { kind, cells, ref: kind === null || cells === null ? null : heatRef(cells, kind) };
  }, [view, kind]);
}

/** 量出容器宽度后再画：画布位图要按实际宽度分配。 */
function StageHost(props: StageProps) {
  const { width, attach } = useHostWidth();
  return (
    <div className="pano-host" ref={attach}>
      {width === null ? null : <StageFrame {...props} width={width} />}
    </div>
  );
}

const KEY_HELP =
  "键盘：方向键移动光标，Shift 加左右方向键平移，加号减号缩放，0 复位，Esc 收起光标。鼠标：滚轮缩放，缩到头后再连滚三下换到更长的周期，拖动平移，在价格轴上拖动拉伸，双击复位。";

/** 操作说明与数据表开关；表展开才渲染。 */
function Footer({ view }: { readonly view: PanoramaView }) {
  const [tableOpen, setTableOpen] = useState(false);
  return (
    <>
      <div className="pano-foot">
        <p className="pano-foot__help">{KEY_HELP}</p>
        <button
          type="button"
          className="btn btn--mini btn--toggle"
          aria-pressed={tableOpen}
          onClick={() => {
            setTableOpen(!tableOpen);
          }}
        >
          数据表
        </button>
      </div>
      {tableOpen ? <DataTable view={view} /> : null}
    </>
  );
}

function PanoramaBody({ block, view }: { readonly block: PanoramaBlock; readonly view: PanoramaView }) {
  const { prefs, update } = usePanoramaPrefs();
  const shown = block.views.find((row) => row.id === prefs.viewId) ?? view;
  const overlays = useOverlays();
  const structures = useStructures(overlays);
  const heat = useHeat(shown, prefs.heat);
  const widen = useCallback(
    (viewId: PanoramaViewId) => {
      update((current) => ({ ...current, viewId }));
    },
    [update],
  );
  const stage = useStage(widen);
  const summaryId = useId();
  const summary = useMemo(
    () => summarize(block.symbol, block.primary_venue, shown, prefs.heat),
    [block.symbol, block.primary_venue, shown, prefs.heat],
  );
  return (
    <div className="pano">
      <Toolbar
        stage={stage}
        view={shown}
        prefs={prefs}
        update={update}
        categories={structures.categories}
        liqEst={overlays.liqEst.payload}
      />
      <StageHost
        view={shown}
        asOfMs={block.as_of_ms}
        heat={heat}
        structures={structures}
        overlays={overlays}
        prefs={prefs}
        stage={stage}
        label={`主战区全景图，${VIEW_NAME[shown.id]}`}
        describedBy={summaryId}
      />
      <Legend heat={heat} drawn={stage.drawn} view={shown} overlays={overlays} prefs={prefs} />
      <p id={summaryId} className="sr-only" data-testid="pano-summary">
        {summary}
      </p>
      <Footer view={shown} />
    </div>
  );
}

/**
 * 主战区全景图：订阅 panorama 块画主图，叠加 HL 持仓层、清算估算带、CEX 批次与两块梯度数据，
 * 现价线随实时价移动。全部经既有数据层取数，本组件不自己发请求。
 */
export function PanoramaCard() {
  return (
    <BlockPanel name="panorama" card="panorama" title="主战区全景图" className="panel--pano" note={cardNote}>
      {(block) => {
        const [first] = block.views;
        return first === undefined ? null : <PanoramaBody block={block} view={first} />;
      }}
    </BlockPanel>
  );
}
