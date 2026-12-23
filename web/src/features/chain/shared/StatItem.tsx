import type { ReactNode } from "react";

export interface StatItemProps {
  readonly label: string;
  readonly children: ReactNode;
  readonly title?: string;
}

/** 指标格（沿用终端页的 .stat）。放在 <dl className="stats"> 里。 */
export function StatItem({ label, children, title }: StatItemProps) {
  return (
    <div className="stat" title={title}>
      <dt className="stat__label">{label}</dt>
      <dd className="stat__value">{children}</dd>
    </div>
  );
}
