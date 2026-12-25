import type { ReactNode } from "react";

import { useLivePrice } from "../../app/hooks.ts";
import { IsolatedCards } from "../../components/IsolatedCards.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { MarketBlock, MaxpainPull, OptionsKpi } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import { fmtAge, fmtRatio, toneOf } from "../../lib/format.ts";
import { fmtExpiry, fmtHours, fmtLevel, fmtSigned, fmtUsdMSigned } from "../../lib/formatMarket.ts";
import { HlMagnetKpi } from "../chain/index.ts";
import { KpiSourceStatus } from "../health/SourceTag.tsx";
import { useReplaying } from "../replay/replayContext.ts";
import { ScoreKpi } from "../score/ScoreKpi.tsx";
import { useBlockView } from "./blockMeta.ts";
import type { BlockView } from "./blockMeta.ts";
import { KpiCell } from "./KpiCell.tsx";
import { MacroKpi } from "./macro/MacroKpi.tsx";
import { PriceKpi } from "./PriceKpi.tsx";

const BIAS_TEXT = { long_only: "只做多", short_only: "只做空" } as const;

function Ma55Kpi({ block }: { readonly block: MarketBlock | null }) {
  const bias = block?.ma55_bias ?? null;
  return (
    <KpiCell
      label="MA55 趋势滤网"
      title="日线收盘价 MA55：现价在其上方只考虑做多，下方只考虑做空"
      {...(bias === null ? {} : { accent: bias === "long_only" ? "up" : "down" })}
      value={
        bias === null ? "—" : <span className={bias === "long_only" ? "tone-up" : "tone-down"}>{BIAS_TEXT[bias]}</span>
      }
      sub={
        <>
          <span>
            MA55 <Num>{fmtLevel(block?.ma55_daily)}</Num>
          </span>
          <span>
            距离 <Pct value={block?.ma55_dist_pct ?? null} />
          </span>
        </>
      }
    />
  );
}

function VolKpi({ kpi }: { readonly kpi: OptionsKpi | null }) {
  return (
    <KpiCell
      label="期权波动率 DVOL"
      title="Deribit DVOL 指数；偏度 = IV(25Δ put) − IV(25Δ call)，在 7 日前后两个交割日之间按剩余时间插值，只有一侧时取那一个"
      value={fmtRatio(kpi?.dvol)}
      sub={
        <>
          <span>
            25Δ 偏度 <Num tone={toneOf(kpi?.skew_25d_7d)}>{fmtSigned(kpi?.skew_25d_7d, 2)}</Num>
          </span>
          <span>
            P/C <Num>{fmtRatio(kpi?.pc_ratio_oi)}</Num>
          </span>
        </>
      }
    />
  );
}

/** Gamma 区只看净 GEX 的符号；净 GEX 为 0 或缺失时不下结论。 */
function gammaRegime(gexM: number | null): string | null {
  if (gexM === null || gexM === 0) return null;
  return gexM > 0 ? "正 Gamma 区" : "负 Gamma 区";
}

/** Flip 是估算出的过零价位，只用来说明现价在它的哪一侧，不据此推断正负 Gamma。 */
function flipSide(price: number | null, flip: number | null): string | null {
  if (price === null || flip === null) return null;
  return price >= flip ? "现价在 Flip 上方" : "现价在 Flip 下方";
}

function GexKpi({ kpi, price }: { readonly kpi: OptionsKpi | null; readonly price: number | null }) {
  const notes = [gammaRegime(kpi?.gex_m ?? null), flipSide(price, kpi?.gamma_flip ?? null)].filter(
    (note): note is string => note !== null,
  );
  return (
    <KpiCell
      label="做市商 GEX / Flip"
      title="按做市商持仓假设（自定基线）估算，口径见期权卡；正 / 负 Gamma 区按净 GEX 的符号判定，Flip 只表示现价相对过零价位的位置"
      value={<span className={`tone-${toneOf(kpi?.gex_m)}`}>{fmtUsdMSigned(kpi?.gex_m)}</span>}
      sub={
        <>
          <span>
            Flip <Num>{fmtLevel(kpi?.gamma_flip)}</Num>
          </span>
          {notes.length > 0 ? <span>{notes.join(" · ")}</span> : null}
        </>
      }
    />
  );
}

function PullKpi({ pull }: { readonly pull: MaxpainPull }) {
  return (
    <KpiCell
      label="痛点磁吸"
      title="磁吸 = 距痛点的 ATR 倍数 × 临近权重 × 该交割日 OI 占比（自定基线），取 7 天内到期、持仓最大的交割日；负值表示向下牵引"
      value={<span className={`tone-${toneOf(pull.pull)}`}>{fmtSigned(pull.pull, 3)}</span>}
      sub={
        <>
          <span>
            痛点 <Num>{fmtLevel(pull.mp_px)}</Num>
          </span>
          <span>
            {fmtExpiry(pull.expiry)} 交割 · 剩 {fmtHours(pull.rem_h)}
          </span>
        </>
      }
    />
  );
}

/** 行情块还没数据 / 延迟 / 过期时，在 KPI 条下方说明（KPI 条不是面板，没有标题栏可挂标记）。 */
function KpiStatus({ view }: { readonly view: BlockView<"market"> }) {
  const { state, level, nowMs } = view;
  const replaying = useReplaying();
  if (state.envelope === null) {
    const text =
      state.status === "no_data"
        ? replaying
          ? "该时刻没有行情概览的快照，价格与下列指标为空。"
          : "行情概览暂无数据：计算节点还没有推送，除实时价外的指标暂为空。"
        : state.status === "error"
          ? `行情概览加载失败：${state.error ?? "未知错误"}`
          : "正在加载行情概览…";
    return (
      <p className={`kpis__status kpis__status--${state.status === "error" ? "stale" : "info"}`} role="status">
        {text}
      </p>
    );
  }
  if (level === null || level === "fresh") return null;
  return (
    <p className={`kpis__status kpis__status--${level}`} role="status">
      行情概览{level === "stale" ? "数据过期" : "数据延迟"}：最后更新于 {fmtAge(nowMs - (confirmedMsOf(state) ?? nowMs))}
      ，除实时价外的指标可能已失真。
    </p>
  );
}

/** 一格画不出来时的占位，其余格子照常。 */
function brokenKpi(retry: () => void): ReactNode {
  return (
    <KpiCell
      label="指标出错"
      value="—"
      sub={
        <button type="button" className="btn btn--mini" onClick={retry}>
          重试
        </button>
      }
    />
  );
}

/** 终端页顶部的 KPI 条：现价（实时）、趋势滤网、期权波动率、GEX、痛点磁吸、综合评分、HL 清算磁力与宏观倒计时（后三张各自订阅 score / hl_positions / macro）。 */
export function KpiBar() {
  const view = useBlockView("market");
  const live = useLivePrice();
  const block = view.payload;
  const kpi = block?.options_kpi ?? null;
  return (
    <section className="kpis kpis--term" aria-label="关键指标">
      <IsolatedCards fallback={brokenKpi} resetKey={block}>
        <PriceKpi block={block} />
        <Ma55Kpi block={block} />
        <VolKpi kpi={kpi} />
        <GexKpi kpi={kpi} price={live.price ?? block?.price ?? null} />
        {block?.maxpain_pull ? <PullKpi pull={block.maxpain_pull} /> : null}
        <ScoreKpi />
        <HlMagnetKpi />
        <MacroKpi />
        <KpiStatus view={view} />
        <KpiSourceStatus />
      </IsolatedCards>
    </section>
  );
}
