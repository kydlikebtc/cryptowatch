import { usePrefs } from "../../../app/prefsContext.ts";
import type { CatCount, SentinelCat } from "../../../contract/index.ts";
import { DIR_FILTERS } from "./sentinelModel.ts";
import type { DirFilter } from "./sentinelModel.ts";
import type { AlertSwitch } from "./useSentinelAlerts.ts";

export interface CatFilterProps {
  readonly counts: readonly CatCount[];
  readonly off: ReadonlySet<SentinelCat>;
  readonly onToggle: (cat: SentinelCat) => void;
}

/** 类别筛选：点一下隐藏 / 显示该类别；数字是服务端统计的近 24 小时事件数。 */
export function CatFilter({ counts, off, onToggle }: CatFilterProps) {
  return (
    <div className="sfeed__cats" role="group" aria-label="类别筛选">
      {counts.map((count) => (
        <button
          key={count.cat}
          type="button"
          className={`scat scat--${count.cat}`}
          aria-pressed={!off.has(count.cat)}
          title={`${count.name}：近 24 小时 ${count.n} 条`}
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

function Switch({
  label,
  title,
  state,
  disabled,
}: {
  readonly label: string;
  readonly title: string;
  readonly state: AlertSwitch;
  readonly disabled: boolean;
}) {
  return (
    <button
      type="button"
      className="swt"
      role="switch"
      aria-checked={state.on}
      title={title}
      disabled={disabled}
      onClick={state.toggle}
    >
      <span className="swt__knob" aria-hidden="true" />
      {label}
    </button>
  );
}

export interface AlertSwitchesProps {
  readonly sound: AlertSwitch;
  readonly notify: AlertSwitch;
  /** 低于这个严重度的事件只高亮、不提醒；写进开关的说明里。 */
  readonly minSeverityText: string;
}

/** 新事件提醒的两个开关，默认都关；历史回放期间停用并写明原因。 */
export function AlertSwitches({ sound, notify, minSeverityText }: AlertSwitchesProps) {
  const { alertsLocked } = usePrefs();
  const disabled = alertsLocked !== null;
  return (
    <div className="sfeed__alerts" role="group" aria-label="新事件提醒">
      <Switch
        label="提示音"
        title={`「${minSeverityText}」及以上的新事件到达时响一声。浏览器要求先在页面上点过一次才能出声。`}
        state={sound}
        disabled={disabled}
      />
      <Switch
        label="浏览器通知"
        title={`「${minSeverityText}」及以上的新事件到达时弹系统通知。打开时浏览器会询问是否允许。`}
        state={notify}
        disabled={disabled}
      />
      {alertsLocked === null ? null : <span className="sfeed__locked tone-na">{alertsLocked}</span>}
    </div>
  );
}
