import type { CrossPrio, Exchange, StageCode } from "../contract/index.ts";
import { exchangeName, exchangeShort } from "./exchange.ts";

/** 每个阶段一个几何记号，保证不靠颜色也能区分。 */
const STAGE_MARK: Readonly<Record<StageCode, string>> = {
  PUMPING: "▲",
  IGNITE: "◆",
  STEALTH: "●",
  WASHOUT: "▼",
  WATCH: "○",
};

export interface StageBadgeProps {
  readonly code: StageCode;
  readonly label: string;
  /** 紧凑模式只显示记号与标签，不加底色。 */
  readonly compact?: boolean;
}

export function StageBadge({ code, label, compact = false }: StageBadgeProps) {
  return (
    <span className={`stage stage--${code}${compact ? " stage--compact" : ""}`} title={code}>
      <span className="stage__mark" aria-hidden="true">
        {STAGE_MARK[code]}
      </span>
      {label}
    </span>
  );
}

export function ExchangeTag({ exchange }: { readonly exchange: Exchange }) {
  return (
    <abbr className={`exch exch--${exchange}`} title={exchangeName(exchange)}>
      {exchangeShort(exchange)}
    </abbr>
  );
}

/** 双所标签：文案来自服务端，这里只按优先级着色。 */
export function CrossTag({ tag, prio }: { readonly tag: string; readonly prio: CrossPrio }) {
  return (
    <span className={`cross cross--p${prio}`}>
      <span className="cross__prio" aria-hidden="true">
        P{prio}
      </span>
      {tag}
    </span>
  );
}

export interface ChipProps {
  readonly children: string;
  readonly tone?: "muted" | "accent" | "warn";
}

export function Chip({ children, tone = "muted" }: ChipProps) {
  return <span className={`chip chip--${tone}`}>{children}</span>;
}
