import { useMemo } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { TABLE_COLUMNS, VIEW_NAME, tableRows } from "../model/summary.ts";

/** 逐列数据表：图的文字替代，看图不便时用它读同一份数据。 */
export function DataTable({ view }: { readonly view: PanoramaView }) {
  const rows = useMemo(() => tableRows(view), [view]);
  return (
    <div className="tblwrap pano-table" tabIndex={0} role="group" aria-label="全景图逐列数据，可滚动">
      <table className="tbl">
        <caption className="sr-only">{VIEW_NAME[view.id]}逐列数据，最新在前</caption>
        <thead>
          <tr>
            {TABLE_COLUMNS.map((name, index) => (
              <th key={name} scope="col" className={`tbl__th tbl__th--${index === 0 ? "left" : "right"}`}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              {row.cells.map((cell, index) =>
                index === 0 ? (
                  <th key={TABLE_COLUMNS[index]} scope="row" className="num pano-table__time">
                    {cell}
                  </th>
                ) : (
                  <td key={TABLE_COLUMNS[index]} className="num pano-table__num">
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
