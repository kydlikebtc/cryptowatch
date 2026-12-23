import type { StatsCell, StatsLine } from "./statsModel.ts";

export interface StatsTableProps {
  /** 读屏用的表名。 */
  readonly label: string;
  readonly windows: readonly number[];
  readonly lines: readonly StatsLine[];
}

function Cell({ cell }: { readonly cell: StatsCell }) {
  return (
    <td className={`tbl__td tbl__td--right num tone-${cell.tone}`}>
      {cell.text}
      {cell.sub === undefined ? null : <span className="shealth__ci">{cell.sub}</span>}
    </td>
  );
}

/** 指标 × 窗口的表：每列一个窗口。 */
export function StatsTable({ label, windows, lines }: StatsTableProps) {
  return (
    <div className="tblwrap">
      <table className="tbl tbl--compact" aria-label={label}>
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left tbl__sticky">
              窗口
            </th>
            {windows.map((hours) => (
              <th key={hours} scope="col" className="tbl__th tbl__th--right">
                {hours} 小时
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => (
            <tr key={line.label} className="tbl__row">
              <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
                {line.label}
              </th>
              {line.cells.map((cell, index) => (
                <Cell key={windows[index]} cell={cell} />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
