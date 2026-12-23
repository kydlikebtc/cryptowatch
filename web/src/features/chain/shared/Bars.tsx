import { useId } from "react";

/**
 * 横向条。宽度用 SVG 的百分比属性给（不写内联样式，也不随卡片宽度拉伸图案）：
 * 实测画实心，推算类画斜纹（hatched）。
 */

interface HatchProps {
  readonly id: string;
  readonly tone: string;
}

function Hatch({ id, tone }: HatchProps) {
  return (
    <defs>
      <pattern id={id} width={5} height={5} patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect className="cbar__hatchbg" data-tone={tone} width={5} height={5} />
        <rect className="cbar__hatch" data-tone={tone} width={2.4} height={5} />
      </pattern>
    </defs>
  );
}

export interface MeterBarProps {
  /** 0–100。 */
  readonly pct: number;
  readonly label: string;
  readonly tone: "accent" | "long" | "short" | "neutral";
  readonly hatched?: boolean;
}

/** 单值条：从左边起，长度 = 百分比。 */
export function MeterBar({ pct, label, tone, hatched = false }: MeterBarProps) {
  const id = useId();
  return (
    <svg className="cbar" role="img" aria-label={label}>
      <title>{label}</title>
      {hatched ? <Hatch id={id} tone={tone} /> : null}
      <rect className="cbar__track" width="100%" height="100%" />
      <rect
        className="cbar__fill"
        data-tone={tone}
        width={`${pct}%`}
        height="100%"
        {...(hatched ? { fill: `url(#${id})` } : {})}
      />
    </svg>
  );
}

export interface BarSegment {
  readonly key: string;
  readonly pct: number;
}

/** 占比条：各段首尾相接，合计 100。段的颜色由 key 对应的样式给。 */
export function SegmentBar({ segments, label }: { readonly segments: readonly BarSegment[]; readonly label: string }) {
  const starts = segments.map((_, index) => segments.slice(0, index).reduce((sum, s) => sum + s.pct, 0));
  return (
    <svg className="cbar cbar--seg" role="img" aria-label={label}>
      <title>{label}</title>
      <rect className="cbar__track" width="100%" height="100%" />
      {segments.map((segment, index) =>
        segment.pct <= 0 ? null : (
          <rect
            key={segment.key}
            className={`cseg cseg--${segment.key}`}
            x={`${starts[index] ?? 0}%`}
            width={`${segment.pct}%`}
            height="100%"
          />
        ),
      )}
    </svg>
  );
}

export interface DivergingBarProps {
  readonly long: number;
  readonly short: number;
  /** 半边的满刻度。 */
  readonly max: number;
  readonly label: string;
}

/** 多空对开条：中线向左为多、向右为空，两侧共用一个刻度。 */
export function DivergingBar({ long, short, max, label }: DivergingBarProps) {
  const half = (value: number): number => (max <= 0 ? 0 : Math.min(50, (value / max) * 50));
  return (
    <svg className="cbar cbar--div" role="img" aria-label={label}>
      <title>{label}</title>
      <rect className="cbar__fill" data-tone="long" x={`${50 - half(long)}%`} width={`${half(long)}%`} height="100%" />
      <rect className="cbar__fill" data-tone="short" x="50%" width={`${half(short)}%`} height="100%" />
      <line className="cbar__mid" x1="50%" x2="50%" y1="0" y2="100%" />
    </svg>
  );
}
