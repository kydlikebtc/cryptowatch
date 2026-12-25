import { InfoTip } from "../../components/InfoTip.tsx";
import { Num } from "../../components/Num.tsx";
import type { BasisAlert, BasisInfo, DerivativesBlock } from "../../contract/index.ts";
import { fmtPct, fmtRatio, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtSigned, orAccumulating } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { lineChart } from "./chart.ts";
import { isLegacyDerivatives } from "./legacyDerivatives.ts";
import { venueName } from "./venues.ts";

const BOX = { width: 320, height: 72, padX: 4, padY: 8 };
const BASIS_DIGITS = 4;

const ALERT_TEXT: Readonly<Record<BasisAlert, string>> = {
  none: "正常",
  regular: "基差告警",
  super: "基差强告警",
};

function pct(value: number | null): string {
  return fmtPct(value, { digits: BASIS_DIGITS });
}

/** 基差近 24 小时小折线（自绘 SVG）：虚线是 30 日均值。 */
export function BasisSpark({ basis }: { readonly basis: BasisInfo }) {
  const chart = lineChart(
    basis.series_24h.map((point) => point.val_pct),
    BOX,
  );
  if (chart === null) {
    return <p className="spark spark--empty tone-na">24h 走势{ACCUMULATING}</p>;
  }
  const label = `基差近 24 小时走势，最低 ${pct(chart.min)}，最高 ${pct(chart.max)}`;
  const meanY = basis.mean30_pct === null ? null : chart.yOf(basis.mean30_pct);
  return (
    <svg
      className="spark"
      viewBox={`0 0 ${BOX.width} ${BOX.height}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={label}
    >
      <title>{label}</title>
      {meanY === null ? null : (
        <line className="spark__mean" x1={0} x2={BOX.width} y1={meanY} y2={meanY} data-testid="basis-mean" />
      )}
      <path className="spark__line" d={chart.path} />
      {/* 图被横向拉伸，圆会变成椭圆：用零长度的圆头线段画末端的点，线宽不随拉伸变化。 */}
      <line className="spark__dot" x1={chart.last.x} x2={chart.last.x} y1={chart.last.y} y2={chart.last.y} />
    </svg>
  );
}

function Cell({ label, children, title }: { readonly label: string; readonly children: React.ReactNode; readonly title?: string }) {
  return (
    <div className="stat" title={title}>
      <dt className="stat__label">
        <InfoTip text={title}>{label}</InfoTip>
      </dt>
      <dd className="stat__value num">{children}</dd>
    </div>
  );
}

function BasisBody({ basis }: { readonly basis: BasisInfo }) {
  const delta = (value: number | null) => orAccumulating(value, (v) => fmtSigned(v, BASIS_DIGITS));
  return (
    <div className="basis">
      <div className="basis__head">
        <div>
          <div className={`basis__val num tone-${toneOf(basis.val_pct)}`}>{pct(basis.val_pct)}</div>
          <div className="basis__venues">
            {basis.venues.map((row) => (
              <span key={row.venue}>
                {venueName(row.venue)} <Num tone={toneOf(row.val_pct)}>{pct(row.val_pct)}</Num>
              </span>
            ))}
          </div>
        </div>
        <span className={`alert alert--${basis.alert}`} role={basis.alert === "none" ? undefined : "status"}>
          {ALERT_TEXT[basis.alert]}
        </span>
      </div>
      <BasisSpark basis={basis} />
      <dl className="stats">
        <Cell label="30 日 z 值" title="(当前 − 30 日均值) ÷ 30 日标准差；近 30 日的历史不到九成时为空">
          {orAccumulating(basis.z30, (v) => fmtSigned(v, 2))}
        </Cell>
        <Cell label="30 日均值 / 标准差">
          {orAccumulating(basis.mean30_pct, pct)} / {orAccumulating(basis.std30_pct, (v) => fmtRatio(v, BASIS_DIGITS))}
        </Cell>
        <Cell label="Δ1h / Δ4h / Δ24h" title="较 1 / 4 / 24 小时前的变化，百分点">
          {delta(basis.d1)} / {delta(basis.d4)} / {delta(basis.d24)}
        </Cell>
        <Cell label="24h 区间" title="每 5 分钟取一点的最低与最高，不是逐分钟极值">
          {pct(basis.min24_pct)} ~ {pct(basis.max24_pct)}
        </Cell>
      </dl>
    </div>
  );
}

/** 告警档怎么判：旧快照只看标记价，现在按两种价格各算一遍、取较低的一档。 */
function alertNote(block: DerivativesBlock): string {
  if (isLegacyDerivatives(block)) return "这份旧快照只按标记价判断，急涨急跌时标记价慢半拍，可能误报";
  return "标记价与最新成交价各算一遍，取较低的一档，两者方向相反或没有最新价时不告警，免得急涨急跌时标记价慢半拍造成误报";
}

/** 永续基差卡：订阅 derivatives 块。告警档由服务端按两种价格取较低者给出，卡上的数值仍是标记价口径。 */
export function BasisCard() {
  return (
    <BlockPanel
      name="derivatives"
      card="basis"
      title="永续基差"
      note={(block) =>
        `基差 = 永续标记价 ÷ 现货价 − 1；当前值与 30 日均值 / z 值、折线的历史同为标记价口径（标记价 1 分钟 K 线收盘，历史每 5 分钟取一点）。告警为自定基线：基差绝对值与 30 日 z 值同时越过阈值才触发，分告警 / 强告警两级，阈值见规则 ${block.rule_version}；${alertNote(block)}。折线中的虚线是 30 日均值。`
      }
    >
      {(block) => <BasisBody basis={block.basis} />}
    </BlockPanel>
  );
}
