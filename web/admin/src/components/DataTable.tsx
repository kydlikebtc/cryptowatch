import type { ReactNode } from "react";

export interface Column<T> {
  readonly header: string;
  readonly render: (row: T) => ReactNode;
  readonly align?: "left" | "right";
}

export interface DataTableProps<T> {
  /** 给读屏用的表名。 */
  readonly caption: string;
  readonly columns: readonly Column<T>[];
  readonly rows: readonly T[];
  readonly rowKey: (row: T) => string | number;
}

export function DataTable<T>({ caption, columns, rows, rowKey }: DataTableProps<T>) {
  return (
    <div className="tblwrap">
      <table className="tbl">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map(({ header, align = "left" }) => (
              <th key={header} scope="col" className={`tbl__th tbl__th--${align}`}>
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className="tbl__row">
              {columns.map(({ header, align = "left", render }) => (
                <td key={header} className={`tbl__td tbl__td--${align}`}>
                  {render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
