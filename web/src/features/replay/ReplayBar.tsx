import "./replay.css";

import { useState, useSyncExternalStore } from "react";

import { usePrefs } from "../../app/prefsContext.ts";
import type { ReplaySource } from "../../data/replaySource.ts";
import type { ReplayApi } from "./replayContext.ts";
import { DEFAULT_STEP_MS, STEPS, neighbour, sliderRange } from "./replayGrid.ts";
import type { TimeBounds } from "./replayGrid.ts";
import { fmtBeijing, localTimeNote } from "./replayTime.ts";
import { OlderContent, SnapshotDetails, SnapshotStatus } from "./SnapshotStatus.tsx";
import { useHistoryIndex } from "./useHistoryIndex.ts";
import type { FetchIndexFn } from "./useHistoryIndex.ts";
import { useSliderDraft } from "./useSliderDraft.ts";

interface ControlsProps {
  readonly atMs: number;
  readonly bounds: TimeBounds | null;
  readonly onMove: (atMs: number) => void;
}

function StepButton(props: { readonly label: string; readonly targetMs: number | null; readonly go: (ms: number) => void }) {
  const { label, targetMs, go } = props;
  return (
    <button
      type="button"
      className="btn btn--mini"
      disabled={targetMs === null}
      {...(targetMs === null ? {} : { title: `到 ${fmtBeijing(targetMs)}` })}
      onClick={() => {
        if (targetMs !== null) go(targetMs);
      }}
    >
      {label}
    </button>
  );
}

function StepSelect({ stepMs, onChange }: { readonly stepMs: number; readonly onChange: (ms: number) => void }) {
  return (
    <label className="field">
      <span className="field__label">步长</span>
      <select
        className="field__input replay__step"
        value={stepMs}
        onChange={(event) => {
          onChange(Number(event.target.value));
        }}
      >
        {STEPS.map((step) => (
          <option key={step.ms} value={step.ms}>
            {step.label}
          </option>
        ))}
      </select>
    </label>
  );
}

/** 滑块与前后一格。按钮从「要去的时刻」接着走，连点几下就走几格，停手才读取一次。 */
function ReplayControls({ atMs, bounds, onMove }: ControlsProps) {
  const [stepMs, setStepMs] = useState(DEFAULT_STEP_MS);
  const slider = useSliderDraft(atMs, onMove);
  const range = sliderRange(bounds, stepMs);
  return (
    <div className="replay__controls">
      <StepButton label="前一格" targetMs={neighbour(slider.shownMs, -1, stepMs, bounds)} go={slider.aim} />
      <input
        type="range"
        className="replay__slider"
        aria-label="回放时刻"
        aria-valuetext={fmtBeijing(slider.shownMs)}
        min={range?.minMs ?? atMs}
        max={range?.maxMs ?? atMs}
        step={stepMs}
        value={slider.shownMs}
        disabled={range === null}
        onChange={(event) => {
          slider.aim(Number(event.target.value));
        }}
      />
      <StepButton label="后一格" targetMs={neighbour(slider.shownMs, 1, stepMs, bounds)} go={slider.aim} />
      <StepSelect stepMs={stepMs} onChange={setStepMs} />
      {slider.shownMs === atMs ? null : (
        <span className="replay__target num" data-testid="replay-target">{`到 ${fmtBeijing(slider.shownMs)}`}</span>
      )}
    </div>
  );
}

export interface ReplayBarProps {
  readonly atMs: number;
  readonly api: ReplayApi;
  readonly source: Pick<ReplaySource, "blockStore" | "started">;
  readonly fetchIndexFn?: FetchIndexFn | undefined;
}

/** 回放期间固定在页面最上方：说清楚看的是哪个时刻、是什么口径、提醒停着，并提供移动与退出。 */
export function ReplayBar({ atMs, api, source, fetchIndexFn }: ReplayBarProps) {
  const store = source.blockStore;
  const ready = useSyncExternalStore(source.started.subscribe, source.started.getState);
  const { bounds, notice } = useHistoryIndex(ready, fetchIndexFn);
  const zoneNote = localTimeNote(atMs);
  const { alertsLocked } = usePrefs();
  return (
    <section className="replay" aria-label="历史回放">
      <div className="replay__head">
        <p className="replay__banner">
          <strong>{`回放中 · ${fmtBeijing(atMs)}（北京时间）`}</strong>
          <span>{"· 这是当时页面显示的内容，不是按当前规则重算的结果"}</span>
        </p>
        <button type="button" className="btn btn--mini btn--primary" onClick={api.exit}>
          回到实时
        </button>
      </div>
      <ReplayControls atMs={atMs} bounds={bounds} onMove={api.moveTo} />
      <div className="replay__foot">
        <SnapshotStatus store={store} />
        {notice === null ? null : <span className="replay__failed">{notice}</span>}
        {zoneNote === null ? null : <span>{zoneNote}</span>}
        {alertsLocked === null ? null : <span>{alertsLocked}</span>}
        <OlderContent store={store} atMs={atMs} />
        <SnapshotDetails store={store} />
      </div>
    </section>
  );
}
