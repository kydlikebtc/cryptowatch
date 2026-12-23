import type { ReactNode } from "react";

import { fmtPct, toneOf } from "../lib/format.ts";
import type { PctOptions, Tone } from "../lib/format.ts";

export interface NumProps {
  readonly children: ReactNode;
  readonly tone?: Tone;
  readonly title?: string;
}

/** 等宽数字。tone 决定状态色。 */
export function Num({ children, tone = "flat", title }: NumProps) {
  return (
    <span className={`num tone-${tone}`} title={title}>
      {children}
    </span>
  );
}

export interface PctProps extends PctOptions {
  readonly value: number | null;
  /** 不按正负着色（例如胜率）。 */
  readonly plain?: boolean;
}

/** 百分数：按正负着色，空值显示占位符。 */
export function Pct({ value, plain = false, ...options }: PctProps) {
  const tone = value === null ? "na" : plain ? "flat" : toneOf(value);
  return <Num tone={tone}>{fmtPct(value, options)}</Num>;
}
