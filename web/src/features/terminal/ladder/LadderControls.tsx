import type { LadderSide } from "../../../contract/index.ts";
import type { CategoryStyle } from "./categories.ts";

const SIDE_LABEL: Readonly<Record<LadderSide, string>> = { upcoming: "参考价位", past: "已发生" };
const SIDE_ORDER: readonly LadderSide[] = ["upcoming", "past"];

export interface CategoryBarProps {
  readonly categories: readonly CategoryStyle[];
  readonly counts: ReadonlyMap<string, number>;
  readonly off: ReadonlySet<string>;
  readonly onToggle: (id: string) => void;
}

function buttonClass({ color, estimate, stale }: CategoryStyle): string {
  return `lcats__btn lcat--${color}${estimate ? " lcats__btn--est" : ""}${stale ? " is-stale" : ""}`;
}

/**
 * 类别开关：点一下隐藏 / 显示该类别的全部条目。
 * 按「参考价位 / 已发生」两侧分组；色标、虚线（推算类）与压暗（数据过期）和条目上的一致。
 */
export function CategoryBar({ categories, counts, off, onToggle }: CategoryBarProps) {
  const sides = SIDE_ORDER.filter((side) => categories.some((category) => category.side === side));
  return (
    <div className="lcats" role="group" aria-label="类别开关">
      {sides.map((side) => (
        <div key={side} className="lcats__side">
          {sides.length > 1 ? <span className="lcats__sidelabel">{SIDE_LABEL[side]}</span> : null}
          {categories
            .filter((category) => category.side === side)
            .map((category) => (
              <button
                key={category.id}
                type="button"
                className={buttonClass(category)}
                aria-pressed={!off.has(category.id)}
                onClick={() => {
                  onToggle(category.id);
                }}
              >
                <span className="lchip__mark" aria-hidden="true" />
                {category.name}
                <span className="lcats__count num">{counts.get(category.id) ?? 0}</span>
              </button>
            ))}
        </div>
      ))}
    </div>
  );
}

/** 关掉的类别会一直记着，容易忘：写明藏了几类，并给一键恢复。没有隐藏时不显示。 */
export function HiddenNotice({ count, onRestore }: { readonly count: number; readonly onRestore: () => void }) {
  if (count === 0) return null;
  return (
    <span className="ladder__hidden">
      <span className="ptag ptag--snap">已隐藏 {count} 类</span>
      <button type="button" className="btn btn--mini" onClick={onRestore}>
        恢复
      </button>
    </span>
  );
}

export interface ViewToggleProps {
  readonly viewPct: number;
  readonly showAll: boolean;
  /** 没有现价时无从截断，开关不可用。 */
  readonly disabled: boolean;
  readonly onChange: (showAll: boolean) => void;
}

/** 「显示全部」：关着时只显示现价 ±viewPct% 内的条目。 */
export function ViewToggle({ viewPct, showAll, disabled, onChange }: ViewToggleProps) {
  return (
    <button
      type="button"
      className="btn btn--mini btn--toggle"
      aria-pressed={showAll}
      disabled={disabled}
      title={disabled ? "还没有现价，暂时显示全部条目" : `关着时只显示现价 ±${viewPct}% 内的条目`}
      onClick={() => {
        onChange(!showAll);
      }}
    >
      显示全部
    </button>
  );
}
