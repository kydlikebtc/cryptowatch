import { useSyncExternalStore } from "react";
import type { ReactNode } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc } from "../../../lib/formatMarket.ts";
import type { Store } from "../../../lib/store.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { HEAT_BASIS, HEAT_NAME } from "../model/describe.ts";
import type { Basis } from "../model/describe.ts";
import { ENTRY_BASIS, entryText } from "../model/entry.ts";
import type { DrawnHeat, HeatModel } from "../model/heat.ts";
import { liqEstText, netSourceText, sourceNotes } from "../model/notes.ts";
import type { Overlays, SourceNote } from "../model/notes.ts";
import { rangeBoxText } from "../model/rangeBox.ts";
import type { PanoramaPrefs } from "../prefs.ts";

/** 图例：实测与推断 / 模型分两组；叠加数据不可用时在对应条目后写明原因。 */

type Swatch = "up" | "down" | "up-hollow" | "down-hollow" | "bubble" | "solid" | "hatch" | "dashed" | "line" | "line-est" | "mark" | "live" | "entry" | "box";

function Key({ kind }: { readonly kind: Swatch }) {
  return <span className={`pano-swatch pano-swatch--${kind}`} aria-hidden="true" />;
}

interface Entry {
  readonly id: string;
  readonly basis: Basis;
  readonly body: ReactNode;
  readonly issue?: string | null;
}

function Ramp({ tone }: { readonly tone: "up" | "down" }) {
  return (
    <span className={`pano-ramp pano-ramp--${tone}`} aria-hidden="true">
      {PANORAMA_CONFIG.heat.alphas.slice(1).map((alpha, index) => (
        <span key={alpha} className={`pano-ramp__step pano-ramp__step--${index + 1}`} />
      ))}
    </span>
  );
}

function heatBody(heat: HeatModel, view: PanoramaView): ReactNode {
  const { kind, ref } = heat;
  if (kind === null) return null;
  const full = ref === null ? null : `满色 ≥ ${fmtBtc(ref)} BTC / 格`;
  if (kind === "net") {
    return (
      <>
        净买 <Ramp tone="up" />（上缘亮线） 净卖 <Ramp tone="down" />（下缘亮线） {full}；{netSourceText(view.net?.venues_used ?? [])}
      </>
    );
  }
  if (kind === "big") {
    const tiers = view.big?.tiers_usd.map((usd) => fmtUsdM(usd / 1e6)).join(" / ");
    return (
      <>
        <Key kind="bubble" /> 上半圆主动买、下半圆主动卖，面积 = 量；描边 = 含最高档{tiers === undefined ? "" : `（三档 ${tiers} 起）`}
      </>
    );
  }
  const [add, sub] = kind === "quad" ? ["开仓", "平仓"] : ["加仓", "减仓"];
  const unknown = kind === "quad" && typeof view.quad?.unknown_pct === "number" ? `；方向不明未入图 ${view.quad.unknown_pct.toFixed(1)}%` : "";
  return (
    <>
      左半多头 <Key kind="up" />
      {add} <Key kind="up-hollow" />
      {sub}，右半空头 <Key kind="down" />
      {add} <Key kind="down-hollow" />
      {sub}；{full}
      {unknown}
    </>
  );
}

/** 结构线与标记来自市场、链上两块，实线条目里两块的都有：各自的状态分开写。 */
function structureIssue(ladder: string | null, chain: string | null): string | null {
  const parts = [ladder, chain === null ? null : `链上条目：${chain}`].filter((part) => part !== null);
  return parts.length === 0 ? null : parts.join("；");
}

function structureEntries(ladder: string | null, chain: string | null): readonly Entry[] {
  return [
    {
      id: "ladder",
      basis: "measured",
      issue: structureIssue(ladder, chain),
      body: <><Key kind="line" /> 结构线，<Key kind="mark" /> 已发生（▲ 偏多 ▼ 偏空 ◆ 无方向）</>,
    },
    {
      id: "chainLadder",
      basis: "inferred",
      issue: chain,
      body: <><Key kind="line-est" /> 虚线 / 空心标记 = 模型或公开聚合推算的条目</>,
    },
  ];
}

type EntryInput = Omit<LegendProps, "drawn">;

/** 画在主画布上、与价格直接有关的几项。 */
function priceEntries(
  { view, overlays, prefs }: Pick<EntryInput, "view" | "overlays" | "prefs">,
  rangeIssue: string | null,
): readonly (Entry | null)[] {
  const { layers } = prefs;
  return [
    layers.candles && view.live_candle !== null
      ? {
          id: "live",
          basis: "measured",
          body: <><Key kind="live" /> <b>未收盘的 K 线</b> 最右侧一根，随实时价更新；热图与泳道不含这一列</>,
        }
      : null,
    layers.entry
      ? {
          id: "entry",
          basis: "measured",
          body: <><Key kind="entry" /> <b>HL 加仓均价</b> {ENTRY_BASIS}；{entryText(view.hl_entry)}</>,
        }
      : null,
    prefs.rangeBox === "off"
      ? null
      : {
          id: "range",
          basis: "measured",
          issue: rangeIssue,
          body: <><Key kind="box" /> <b>动态箱体</b> {rangeBoxText(overlays.range.payload, prefs.rangeBox)}</>,
        },
  ];
}

function entriesOf({ heat, view, overlays, prefs }: EntryInput, notes: ReadonlyMap<string, SourceNote>): readonly Entry[] {
  const { layers } = prefs;
  const issue = (id: string): string | null => notes.get(id)?.issue ?? null;
  const entries: (Entry | null)[] = [
    heat.kind === null
      ? null
      : { id: "heat", basis: HEAT_BASIS[heat.kind], body: <><b>{HEAT_NAME[heat.kind]}</b> {heatBody(heat, view)}</> },
    ...priceEntries({ view, overlays, prefs }, issue("range")),
    layers.liq || layers.pos
      ? {
          id: "hl",
          basis: "measured",
          issue: issue("hl"),
          body: <><Key kind="solid" /> <b>HL 清算地图 / 成本带</b> 被追踪地址，绿 = 多头、红 = 空头</>,
        }
      : null,
    layers.liq
      ? {
          id: "liqEst",
          basis: "inferred",
          issue: issue("liqEst"),
          body: <><Key kind="hatch" /> <b>清算估算带</b> {liqEstText(overlays.liqEst.payload)}</>,
        }
      : null,
    layers.pos
      ? {
          id: "cex",
          basis: "inferred",
          issue: issue("cex"),
          body: <><Key kind="dashed" /> <b>CEX 批次成本区</b> 从左到右为币安、Bybit、OKX，颜色越实置信度越高</>,
        }
      : null,
    ...(layers.lines || layers.markers ? structureEntries(issue("ladder"), issue("chainLadder")) : []),
  ];
  return entries.filter((entry): entry is Entry => entry !== null);
}

export interface LegendProps {
  readonly heat: HeatModel;
  /** 画布上实际画出来的热图；还没画为 null。 */
  readonly drawn: Store<DrawnHeat | null>;
  readonly view: PanoramaView;
  readonly overlays: Overlays;
  readonly prefs: PanoramaPrefs;
}

const GROUPS: readonly { readonly basis: Basis; readonly name: string }[] = [
  { basis: "measured", name: "实测 / 已发生" },
  { basis: "inferred", name: "推断 / 模型" },
];

export function Legend({ drawn, ...props }: LegendProps) {
  const shown = useSyncExternalStore(drawn.subscribe, drawn.getState);
  const notes = new Map(sourceNotes(props.overlays).map((note) => [note.id as string, note]));
  const entries = entriesOf({ ...props, heat: shown ?? props.heat }, notes);
  return (
    <div className="pano-legend">
      {GROUPS.map((group) => {
        const own = entries.filter((entry) => entry.basis === group.basis);
        if (own.length === 0) return null;
        return (
          <section key={group.basis} className={`pano-legend__group pano-legend__group--${group.basis}`} aria-label={`图例：${group.name}`}>
            <span className={`pano-basis pano-basis--${group.basis}`}>{group.name}</span>
            <ul className="pano-legend__list">
              {own.map((entry) => (
                <li key={entry.id}>
                  {entry.body}
                  {typeof entry.issue === "string" ? <span className="pano-issue">（{entry.issue}）</span> : null}
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
