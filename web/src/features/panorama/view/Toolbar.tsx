import { useId, useSyncExternalStore } from "react";

import { PANORAMA_VIEW_IDS } from "../../../contract/index.ts";
import type { LiqEstBlock, PanoramaView, PanoramaViewId } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { isDefaultViewport, rebaseViewport } from "../geometry/viewport.ts";
import { latestPrice } from "../model/candles.ts";
import type { HeatKind } from "../model/heat.ts";
import type { RangeBoxMode } from "../model/rangeBox.ts";
import type { StructureCategory } from "../model/structures.ts";
import { VIEW_NAME, windowText } from "../model/summary.ts";
import { toggleCategory, toggleLayer } from "../prefs.ts";
import type { LayerKey, PanoramaPrefs } from "../prefs.ts";
import type { StageHandle } from "./useStage.ts";

/** 工具条：视图切换、缩放与价格轴、图层开关、梯度类别开关。全部是原生控件，键盘可达。 */

export type UpdatePrefs = (change: (prefs: PanoramaPrefs) => PanoramaPrefs) => void;

interface Option<T> {
  readonly value: T;
  readonly label: string;
  readonly title?: string;
}

interface SegmentedProps<T> {
  readonly legend: string;
  readonly options: readonly Option<T>[];
  readonly value: T;
  readonly onChange: (value: T) => void;
}

function Segmented<T extends string | null>({ legend, options, value, onChange }: SegmentedProps<T>) {
  const name = useId();
  return (
    <fieldset className="seg pano-seg">
      <legend className="sr-only">{legend}</legend>
      {options.map((option) => (
        <label key={option.value ?? "none"} className="seg__item" title={option.title}>
          <input
            type="radio"
            name={name}
            className="sr-only"
            checked={value === option.value}
            onChange={() => {
              onChange(option.value);
            }}
          />
          <span className="seg__face">{option.label}</span>
        </label>
      ))}
    </fieldset>
  );
}

const VIEW_OPTIONS: readonly Option<PanoramaViewId>[] = PANORAMA_VIEW_IDS.map((id) => ({
  value: id,
  label: id,
  title: VIEW_NAME[id],
}));

const HEAT_OPTIONS: readonly Option<HeatKind | null>[] = [
  { value: "net", label: "主动净量", title: "推断，只用币安永续与现货：每个价格桶里的主动买减主动卖" },
  { value: "quad", label: "四象限", title: "推断，用三所持仓量变化加币安的价格与主动买卖：开多、平多、开空、平空" },
  { value: "hl", label: "HL 大户", title: "实测：被追踪大户在该价位的加减仓" },
  { value: "big", label: "大额成交", title: "实测：大额主动成交，按母单分档" },
  { value: null, label: "关" },
];

const LAYER_OPTIONS: readonly { readonly key: LayerKey; readonly label: string }[] = [
  { key: "candles", label: "K 线" },
  { key: "lines", label: "结构线" },
  { key: "markers", label: "已发生" },
  { key: "price", label: "现价线" },
  { key: "entry", label: "加仓均价" },
  { key: "liq", label: "清算带" },
  { key: "pos", label: "持仓带" },
  { key: "lanes", label: "时间泳道" },
];

const RANGE_BOX_OPTIONS: readonly Option<RangeBoxMode>[] = [
  { value: "1h", label: "1H", title: "1 小时动态箱体" },
  { value: "4h", label: "4H", title: "4 小时动态箱体" },
  { value: "both", label: "双", title: "1 小时与 4 小时动态箱体都画" },
  { value: "off", label: "关" },
];

interface ToggleProps {
  readonly on: boolean;
  readonly label: string;
  readonly onToggle: () => void;
}

function Toggle({ on, label, onToggle }: ToggleProps) {
  return (
    <button type="button" className="btn btn--mini btn--toggle" aria-pressed={on} onClick={onToggle}>
      {label}
    </button>
  );
}

interface ZoomProps {
  readonly stage: StageHandle;
  readonly view: PanoramaView;
}

/** 缩放与价格范围：滚轮、拖动能做的，按钮都能做（触屏与键盘用户用）。 */
function ZoomButtons({ stage, view }: ZoomProps) {
  const { controller, viewport: store } = stage;
  const viewport = rebaseViewport(useSyncExternalStore(store.subscribe, store.getState), view);
  const { stepFactor } = PANORAMA_CONFIG.zoom;
  const latest = latestPrice(view);
  return (
    <div className="pano-group" role="group" aria-label="缩放与价格范围">
      <button type="button" className="btn btn--mini" aria-label="放大时间轴" onClick={() => { controller.zoom(stepFactor); }}>
        ＋
      </button>
      <button type="button" className="btn btn--mini" aria-label="缩小时间轴" onClick={() => { controller.zoom(1 / stepFactor); }}>
        −
      </button>
      <button
        type="button"
        className="btn btn--mini btn--toggle"
        aria-pressed={viewport.price === null}
        disabled={latest === null}
        title="价格轴随可见 K 线的高低点自动调整"
        onClick={() => { controller.priceRange(latest ?? 0, null); }}
      >
        价格自适应
      </button>
      {PANORAMA_CONFIG.price.presetsPct.map((pct) => (
        <button
          key={pct}
          type="button"
          className="btn btn--mini"
          disabled={latest === null}
          title={`价格轴固定为最近一根 K 线的价格上下 ${pct}%`}
          onClick={() => { controller.priceRange(latest ?? 0, pct); }}
        >
          ±{pct}%
        </button>
      ))}
      <button type="button" className="btn btn--mini" disabled={isDefaultViewport(viewport)} onClick={controller.reset}>
        复位
      </button>
    </div>
  );
}

export interface ToolbarProps extends ZoomProps {
  readonly prefs: PanoramaPrefs;
  readonly update: UpdatePrefs;
  readonly categories: readonly StructureCategory[];
  readonly liqEst: LiqEstBlock | null;
}

function CategoryToggles({ categories, prefs, update }: Pick<ToolbarProps, "categories" | "prefs" | "update">) {
  if (categories.length === 0) return null;
  const off = categories.filter((category) => prefs.offCats.includes(category.id)).length;
  return (
    <details className="pano-cats">
      <summary>
        结构类别{off > 0 ? `（已关 ${off} 类）` : ""}
      </summary>
      <div className="lcats__side" role="group" aria-label="结构类别开关">
        {categories.map((category) => (
          <button
            key={category.id}
            type="button"
            className={`lcats__btn pano-cat--${category.index % 8}`}
            aria-pressed={!prefs.offCats.includes(category.id)}
            onClick={() => {
              update((current) => toggleCategory(current, category.id));
            }}
          >
            <span className={category.estimate ? "pano-key pano-key--est" : "pano-key"} aria-hidden="true" />
            {category.name}
            <span className="lcats__count num">{category.count}</span>
          </button>
        ))}
      </div>
    </details>
  );
}

export function Toolbar({ stage, view, prefs, update, categories, liqEst }: ToolbarProps) {
  const profiles = liqEst?.profiles.map((row) => ({ value: row.id, label: windowText(row.window_h) })) ?? [];
  return (
    <div className="pano-bar">
      <div className="pano-row">
        <Segmented
          legend="时间范围"
          options={VIEW_OPTIONS}
          value={prefs.viewId}
          onChange={(viewId) => { update((current) => ({ ...current, viewId })); }}
        />
        <ZoomButtons stage={stage} view={view} />
      </div>
      <div className="pano-row">
        <span className="pano-row__name">足迹热图</span>
        <Segmented
          legend="足迹热图"
          options={HEAT_OPTIONS}
          value={prefs.heat}
          onChange={(heat) => { update((current) => ({ ...current, heat })); }}
        />
        <div className="pano-group" role="group" aria-label="图层开关">
          {LAYER_OPTIONS.map(({ key, label }) => (
            <Toggle key={key} on={prefs.layers[key]} label={label} onToggle={() => { update((current) => toggleLayer(current, key)); }} />
          ))}
        </div>
        <span className="pano-row__name">箱体框</span>
        <Segmented
          legend="箱体框"
          options={RANGE_BOX_OPTIONS}
          value={prefs.rangeBox}
          onChange={(rangeBox) => { update((current) => ({ ...current, rangeBox })); }}
        />
        {prefs.layers.liq && profiles.length > 0 ? (
          <>
            <span className="pano-row__name">估算窗口</span>
            <Segmented
              legend="清算估算带的窗口"
              options={profiles}
              value={prefs.liqProfile}
              onChange={(liqProfile) => { update((current) => ({ ...current, liqProfile })); }}
            />
          </>
        ) : null}
      </div>
      <CategoryToggles categories={categories} prefs={prefs} update={update} />
    </div>
  );
}
