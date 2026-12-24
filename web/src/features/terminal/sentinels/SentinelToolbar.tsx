import type { CatCount, SentinelCat } from "../../../contract/index.ts";
import { DIR_FILTERS } from "./sentinelModel.ts";
import type { DirFilter } from "./sentinelModel.ts";
import type { FeedView } from "./sentinelFilter.ts";

export interface ViewSwitchProps {
  readonly value: FeedView;
  readonly recentN: number;
  /** 近 24 小时重要事件总数；当时没有这份清单时为 null。 */
  readonly importantN: number | null;
  readonly onChange: (value: FeedView) => void;
}

/** 看哪个列表：最近的事件，或近 24 小时的重要事件（不会被提示类事件挤掉）。 */
export function ViewSwitch({ value, recentN, importantN, onChange }: ViewSwitchProps) {
  const options = [
    { id: "recent", label: "最近", n: String(recentN) },
    { id: "important", label: "重要（24 小时）", n: importantN === null ? "—" : String(importantN) },
  ] as const;
  return (
    <fieldset className="seg seg--mini">
      <legend className="sr-only">列表范围</legend>
      {options.map(({ id, label, n }) => (
        <label key={id} className="seg__item">
          <input
            type="radio"
            name="sentinel-view"
            className="sr-only"
            checked={value === id}
            onChange={() => {
              onChange(id);
            }}
          />
          <span className="seg__face">
            {label} <span className="scat__n num">{n}</span>
          </span>
        </label>
      ))}
    </fieldset>
  );
}

export interface CatFilterProps {
  readonly counts: readonly CatCount[];
  /** 数字数的是什么，写进悬停说明。 */
  readonly countOf: string;
  readonly off: readonly SentinelCat[];
  readonly onToggle: (cat: SentinelCat) => void;
}

/** 类别筛选：点一下隐藏 / 显示该类别；数字是近 24 小时的事件数（看重要清单时只数清单里的）。 */
export function CatFilter({ counts, countOf, off, onToggle }: CatFilterProps) {
  return (
    <div className="sfeed__cats" role="group" aria-label="类别筛选">
      {counts.map((count) => (
        <button
          key={count.cat}
          type="button"
          className={`scat scat--${count.cat}`}
          aria-pressed={!off.includes(count.cat)}
          title={`${count.name}：${countOf} ${count.n} 条`}
          onClick={() => {
            onToggle(count.cat);
          }}
        >
          {count.name}
          <span className="scat__n num">{count.n}</span>
        </button>
      ))}
    </div>
  );
}

export interface DirFilterBarProps {
  readonly value: DirFilter;
  readonly onChange: (value: DirFilter) => void;
}

export function DirFilterBar({ value, onChange }: DirFilterBarProps) {
  return (
    <fieldset className="seg seg--mini">
      <legend className="sr-only">方向筛选</legend>
      {DIR_FILTERS.map((option) => (
        <label key={option.id} className="seg__item">
          <input
            type="radio"
            name="sentinel-dir"
            className="sr-only"
            checked={value === option.id}
            onChange={() => {
              onChange(option.id);
            }}
          />
          <span className="seg__face">{option.label}</span>
        </label>
      ))}
    </fieldset>
  );
}
