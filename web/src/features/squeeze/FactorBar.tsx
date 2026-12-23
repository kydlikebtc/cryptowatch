import { FACTOR_KEYS } from "../../contract/index.ts";
import type { FactorRules, FactorScores } from "../../contract/index.ts";

export interface FactorBarProps {
  readonly scores: FactorScores;
  readonly factors: FactorRules;
  /** 总分上限（rules.score_cap），决定条的满刻度。 */
  readonly cap: number;
}

const BAR_HEIGHT = 5;

interface Segment {
  readonly key: string;
  readonly x: number;
  readonly width: number;
}

/** 各因子得分首尾相接；合计超过上限时按比例压缩到满刻度。 */
function layout(scores: FactorScores, cap: number): readonly Segment[] {
  const total = FACTOR_KEYS.reduce((sum, key) => sum + scores[key], 0);
  const unit = total > cap ? cap / total : 1;
  return FACTOR_KEYS.reduce<readonly Segment[]>((segments, key) => {
    const last = segments.at(-1);
    const x = last ? last.x + last.width : 0;
    return [...segments, { key, x, width: scores[key] * unit }];
  }, []);
}

/**
 * 六因子得分构成条。用 SVG 属性而不是内联 style 画宽度，
 * 这样在严格的 CSP（style-src 不含 unsafe-inline）下也能正常显示。
 */
export function FactorBar({ scores, factors, cap }: FactorBarProps) {
  const summary = FACTOR_KEYS.map((key) => `${factors[key].label} ${scores[key]}`).join(" · ");
  return (
    <svg
      className="fbar"
      viewBox={`0 0 ${cap} ${BAR_HEIGHT}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={`得分构成：${summary}`}
    >
      <title>{summary}</title>
      <rect className="fbar__track" x={0} y={0} width={cap} height={BAR_HEIGHT} />
      {layout(scores, cap).map((segment) => (
        <rect
          key={segment.key}
          className={`fbar__seg fbar__seg--${segment.key}`}
          x={segment.x}
          y={0}
          width={segment.width}
          height={BAR_HEIGHT}
        />
      ))}
    </svg>
  );
}
