import { useId } from "react";
import type { ReactNode } from "react";

import { InfoTip } from "../../components/InfoTip.tsx";

export interface KpiCellProps {
  readonly label: string;
  readonly value: ReactNode;
  readonly sub: ReactNode;
  /** 标签右侧的小标记。 */
  readonly tag?: ReactNode;
  /** 顶部色条：看多 / 看空。 */
  readonly accent?: "up" | "down";
  /** 口径说明：整格悬停可见，点标签也能打开（触屏、键盘）。 */
  readonly title?: string;
}

/** 终端页 KPI 条的一格（与妖币页的 KPI 同一套视觉）。 */
export function KpiCell({ label, value, sub, tag, accent, title }: KpiCellProps) {
  const id = useId();
  return (
    <div className={accent ? `kpi kpi--${accent}` : "kpi"} role="group" aria-labelledby={id} title={title}>
      <div className="kpi__label">
        <span id={id}>
          <InfoTip text={title}>{label}</InfoTip>
        </span>
        {tag}
      </div>
      <div className="kpi__value num">{value}</div>
      <div className="kpi__sub">{sub}</div>
    </div>
  );
}
