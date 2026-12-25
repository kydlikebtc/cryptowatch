import type { CexTilt, CexVenue, TiltDerived, TiltRow } from "../../../contract/index.ts";
import { fmtDateTime, fmtPct, fmtRatio, toneOf } from "../../../lib/format.ts";
import { fmtSigned } from "../../../lib/formatMarket.ts";
import { HintTh } from "../../../components/HintTh.tsx";
import { Num } from "../../../components/Num.tsx";
import { venueName } from "../../terminal/venues.ts";
import { baselineValueText, kindText, tiltStoppedAt } from "./cexModel.ts";

interface CellProps {
  readonly value: number | null;
  /** 场所停用或该行断更：空缺写「—」，不是在积累历史。 */
  readonly disabled: boolean;
  readonly format: (value: number) => string;
  /** 按正负着色（变化量用；分位与 z 不着色）。 */
  readonly signed?: boolean;
  readonly strong?: boolean;
}

function BaselineCell({ value, disabled, format, signed = false, strong = false }: CellProps) {
  const tone = value === null ? "na" : signed ? toneOf(value) : "flat";
  const text = <Num tone={tone}>{baselineValueText(value, disabled, format)}</Num>;
  return <td className="tbl__td tbl__td--right">{strong ? <strong>{text}</strong> : text}</td>;
}

interface RowProps {
  readonly row: TiltRow;
  readonly disabled: boolean;
  readonly zMin: number;
  readonly blockAsOfMs: number;
}

function TiltRowView({ row, disabled: off, zMin, blockAsOfMs }: RowProps) {
  const stoppedAt = tiltStoppedAt(row, blockAsOfMs);
  const disabled = off || stoppedAt !== null;
  return (
    <tr className={disabled ? "tbl__row ctilt__off" : "tbl__row"} data-testid="tilt-row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
        {venueName(row.venue)}
      </th>
      <td className="tbl__td tbl__td--left">
        {kindText(row.venue, row.kind)}
        {off ? <span className="ptag ptag--soon ctilt__tag">已停用</span> : null}
        {off || stoppedAt === null ? null : (
          <span className="ptag ptag--soon ctilt__tag" title="这一行的接口没有新数据：占比与变化都是那时的，不是现在的">
            数据停在 {fmtDateTime(stoppedAt)}
          </span>
        )}
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={row.long_share_pct === null ? "na" : "flat"}>
          {fmtPct(row.long_share_pct, { digits: 1, signed: false })}
        </Num>
      </td>
      <BaselineCell value={row.d1h} disabled={disabled} format={(v) => fmtSigned(v, 2)} signed />
      <BaselineCell value={row.d24h} disabled={disabled} format={(v) => fmtSigned(v, 2)} signed />
      <BaselineCell value={row.pctl} disabled={disabled} format={(v) => `${v.toFixed(0)}%`} />
      <BaselineCell
        value={row.z}
        disabled={disabled}
        format={(v) => fmtSigned(v, 2)}
        strong={row.z !== null && Math.abs(row.z) >= zMin}
      />
    </tr>
  );
}

const HEADERS: readonly (readonly [string, "left" | "right", string?])[] = [
  ["场所", "left"],
  ["口径", "left"],
  ["多头占比", "right", "多 ÷（多 + 空）"],
  ["Δ1h", "right", "较 1 小时前的变化，百分点"],
  ["Δ24h", "right", "较 24 小时前的变化，百分点"],
  ["历史分位", "right", "在该口径自己的历史里排第几"],
  ["z 值", "right", "偏离自己历史均值几个标准差；达到共识门槛的加粗"],
];

export interface TiltTableProps {
  readonly tilt: CexTilt;
  readonly disabled: ReadonlySet<CexVenue>;
  /** 整块的计算时刻，用来判断哪一行已经断更。 */
  readonly asOfMs: number;
}

/** 七行多头占比：两所大户 / 精英各三个口径，Bybit 只有全体账户。 */
export function TiltTable({ tilt, disabled, asOfMs }: TiltTableProps) {
  return (
    <div className="tblwrap">
      <table className="tbl tbl--compact" aria-label="多头占比">
        <thead>
          <tr>
            {HEADERS.map(([label, align, title], index) => (
              <HintTh
                key={label}
                scope="col"
                hint={title}
                className={`tbl__th tbl__th--${align}${index === 0 ? " tbl__sticky" : ""}`}
              >
                {label}
              </HintTh>
            ))}
          </tr>
        </thead>
        <tbody>
          {tilt.rows.map((row) => (
            <TiltRowView
              key={`${row.venue}:${row.kind}`}
              row={row}
              disabled={disabled.has(row.venue)}
              zMin={tilt.consensus.z_min}
              blockAsOfMs={asOfMs}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DerivedRow({ row }: { readonly row: TiltDerived }) {
  return (
    <tr>
      <th scope="row">{venueName(row.venue)}</th>
      <td className="num">{row.size_ratio === null ? "—" : `${fmtRatio(row.size_ratio)} 倍`}</td>
      <td className="num">{row.divergence_pp === null ? "—" : `${fmtSigned(row.divergence_pp, 1)} 个百分点`}</td>
      <td className="num">{fmtSigned(row.net_long_index, 2)}</td>
    </tr>
  );
}

/** 由三个口径推出的指标：只有币安与 OKX 有。 */
export function DerivedTable({ rows }: { readonly rows: readonly TiltDerived[] }) {
  return (
    <div className="tblwrap">
      <table className="lvls ctags" aria-label="派生指标">
        <thead>
          <tr>
            <th scope="col">派生</th>
            <HintTh scope="col" hint="大户里平均一个多头户的仓位，是一个空头户的几倍">
              户均仓位比
            </HintTh>
            <HintTh scope="col" hint="大户账户多头占比 − 全体账户多头占比">
              与全体的分歧
            </HintTh>
            <HintTh scope="col" hint="2 × 大户持仓多头占比 − 1；只是指数，不能换算成币数量">
              净多指数
            </HintTh>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <DerivedRow key={row.venue} row={row} />
          ))}
        </tbody>
      </table>
    </div>
  );
}
