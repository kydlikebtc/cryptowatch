import { useId } from "react";
import type { ReactNode } from "react";

export interface KpiCellProps {
  readonly label: string;
  readonly value: ReactNode;
  readonly sub: ReactNode;
  /** 标签右侧的小标记。 */
  readonly tag?: ReactNode;
  /** 顶部色条：看多 / 看空 / 占位。 */
  readonly accent?: "up" | "down" | "soon";
  readonly title?: string;
}

/** 终端页 KPI 条的一格（与妖币页的 KPI 同一套视觉）。 */
export function KpiCell({ label, value, sub, tag, accent, title }: KpiCellProps) {
  const id = useId();
  return (
    <div className={accent ? `kpi kpi--${accent}` : "kpi"} role="group" aria-labelledby={id} title={title}>
      <div className="kpi__label">
        <span id={id}>{label}</span>
        {tag}
      </div>
      <div className="kpi__value num">{value}</div>
      <div className="kpi__sub">{sub}</div>
    </div>
  );
}
