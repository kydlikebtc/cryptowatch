import type { FactorRow } from "../../contract/index.ts";
import { fmtDateTime } from "../../lib/format.ts";
import { factorEvidence } from "./evidenceModel.ts";
import {
  FAMILY_TEXT,
  LAYER_TEXT,
  baselineText,
  normText,
  pointsText,
  pointsTone,
  rawText,
  scopeText,
  shareText,
} from "./scoreModel.ts";

export interface FactorTableProps {
  /** 读屏用的表名。 */
  readonly label: string;
  readonly rows: readonly FactorRow[];
  /** 这份快照带有长历史检验的结论；旧快照没有。 */
  readonly tested: boolean;
}

const COLUMNS = [
  { name: "因子", title: "名称与所属的族", left: true },
  { name: "级别", title: "层 · 历史级别：A 可回补 2 年以上；B 只有几个月或历史是代理口径；C 只能从记录之日起积累", left: true },
  { name: "原始值", title: "当时的原始读数" },
  { name: "标准化", title: "换算到 −1 到 1；取不到时写原因" },
  { name: "得分 / 权重", title: "正为偏多、负为偏空，绝对值不超过权重" },
  { name: "基线样本", title: "标准化用了多少个历史正式格；括号里是其中由长历史回灌的占比" },
  { name: "长历史检验", title: "用几年的历史看这个因子与之后收益有没有关系；小字是下结论的那个窗口", left: true },
] as const;

function Row({ row, tested }: { readonly row: FactorRow; readonly tested: boolean }) {
  const evidence = factorEvidence(row, tested);
  const seen = row.as_of_ms === null ? "没有可用的输入" : `最新输入 ${fmtDateTime(row.as_of_ms)}`;
  const covered = row.coverage === null ? "" : ` · 窗口覆盖 ${shareText(row.coverage)}`;
  const scope = scopeText(row.id);
  const missing = row.reason === null ? "" : " tone-na";
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky" title={`${row.id} · ${seen}${covered}`}>
        {row.label}
        <span className="scorecard__family">{FAMILY_TEXT[row.family]}</span>
        {scope === null ? null : <span className="scorecard__sub">{scope}</span>}
        {row.parity === "proxy" ? (
          <span className="ptag scorecard__proxy" title="长历史用的是近似口径，与线上不完全相同">
            历史口径不同
          </span>
        ) : null}
      </th>
      <td className="tbl__td tbl__td--left">
        {LAYER_TEXT[row.layer]} · {row.history_class}
      </td>
      <td className="tbl__td tbl__td--right num">{rawText(row)}</td>
      <td className={`tbl__td tbl__td--right num${missing}`}>{normText(row)}</td>
      <td className={`tbl__td tbl__td--right num tone-${pointsTone(row)}`}>{pointsText(row)}</td>
      <td className="tbl__td tbl__td--right num">{baselineText(row)}</td>
      <td className="tbl__td tbl__td--left" title={evidence.title}>
        {evidence.text}
        {evidence.sub === null ? null : <span className="scorecard__sub num">{evidence.sub}</span>}
      </td>
    </tr>
  );
}

/** 因子表：每个因子一行，顺序同规则文件。 */
export function FactorTable({ label, rows, tested }: FactorTableProps) {
  return (
    <div className="tblwrap">
      <table className="tbl tbl--compact" aria-label={label}>
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th
                key={column.name}
                scope="col"
                title={column.title}
                className={`tbl__th tbl__th--${"left" in column ? "left" : "right"}${column.name === "因子" ? " tbl__sticky" : ""}`}
              >
                {column.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <Row key={row.id} row={row} tested={tested} />
          ))}
        </tbody>
      </table>
    </div>
  );
}
