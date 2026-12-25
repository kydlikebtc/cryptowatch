import "./score.css";

import { useCallback, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { useServices } from "../../app/servicesContext.ts";
import { Num } from "../../components/Num.tsx";
import type { ScoreBlock, ScorePreview, ScoreRange } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import { DASH, fmtAge, fmtRatio, fmtTime } from "../../lib/format.ts";
import { fmtSigned } from "../../lib/formatMarket.ts";
import { useReplaying } from "../replay/replayContext.ts";
import { KpiCell } from "../terminal/KpiCell.tsx";
import { ScoreDrawer } from "./ScoreDrawer.tsx";
import { BAND_TEXT, NO_SCORE, bandTone, scoreText, shareText, statusText } from "./scoreModel.ts";
import { useScoreView } from "./useScoreView.ts";
import type { ScoreBlockView } from "./useScoreView.ts";

const LABEL = "综合评分";
const TITLE = "各因子按预设或回测得到的方向与权重加总，−100（偏空）到 +100（偏多）；每 4 小时一个正式值";

/** 延迟、过期或刷新失败时的标记；都正常就什么都不显示。 */
function AgeTag({ view }: { readonly view: ScoreBlockView }) {
  const { state, level, nowMs } = view;
  if (state.envelope === null) return null;
  const late = level === "delayed" || level === "stale";
  if (!late && state.error === null) return null;
  const text = late ? (level === "stale" ? "数据过期" : "数据延迟") : "刷新失败";
  const age = `最后更新于 ${fmtAge(nowMs - (confirmedMsOf(state) ?? nowMs))}`;
  return (
    <span
      className={`fresh__tag fresh__tag--${level === "stale" ? "stale" : "delayed"}`}
      role="status"
      title={state.error === null ? age : `${age}；${state.error}`}
    >
      {text}
    </span>
  );
}

/** 最低到最高只由这么多个正式分数得出：刚上线那几天只有几个，不写出来会被当成整 30 天的范围。 */
function RangeText({ range, cells }: { readonly range: ScoreRange | null; readonly cells: number }) {
  if (range === null) return <span>近 30 日 还没有正式分数</span>;
  const tail = `${cells} 个正式分数的第 10–90 百分位 ${fmtRatio(range.p10, 0)} 至 ${fmtRatio(range.p90, 0)}`;
  return (
    <span title={tail}>
      近 30 日{" "}
      <Num>
        {fmtSigned(range.min, 0)} 至 {fmtSigned(range.max, 0)}
      </Num>
      {` · ${cells} 格`}
    </span>
  );
}

function PreviewText({ preview }: { readonly preview: ScorePreview | null }) {
  if (preview === null) return null;
  const text = preview.band === null ? NO_SCORE : `${scoreText(preview.score)} ${BAND_TEXT[preview.band]}`;
  return (
    <span className="scorecard__preview" title="两个正式值之间的整点读数，只供参考，不落库、不进任何统计">
      小时预览 {fmtTime(preview.as_of_ms)} <Num tone={bandTone(preview.band)}>{text}</Num>
    </span>
  );
}

function Value({ block }: { readonly block: ScoreBlock }) {
  const { live } = block;
  if (live.score === null) return <span className="scorecard__none">{NO_SCORE}</span>;
  return (
    <span className={`tone-${bandTone(live.band)}`}>
      {scoreText(live.score)} <span className="scorecard__band">{live.band_label}</span>
    </span>
  );
}

function Details({ block }: { readonly block: ScoreBlock }) {
  const { live } = block;
  return (
    <>
      <span className="scorecard__status">{statusText(live, block.disclosure)}</span>
      <span title="有数据的因子权重占全部权重的比例；低于规则门槛时不给分数">
        覆盖率 <Num>{shareText(live.coverage)}</Num>
      </span>
      <span title="核心层因子里有数据的权重占比">
        核心层 <Num>{shareText(live.core_coverage)}</Num>
      </span>
      <RangeText range={block.range_30d} cells={block.history.length} />
      <PreviewText preview={block.preview} />
      {live.conflict.reason === null ? null : (
        <span className="scorecard__conflict" role="note">
          拥挤提示：{live.conflict.reason}
        </span>
      )}
    </>
  );
}

/** 有数据时的卡片：摘要加「口径与局限」抽屉；抽屉关闭后焦点还给按钮。 */
function LoadedKpi({ block, view }: { readonly block: ScoreBlock; readonly view: ScoreBlockView }) {
  const [open, setOpen] = useState(false);
  const openRef = useRef<HTMLButtonElement>(null);
  const close = useCallback((): void => {
    setOpen(false);
    openRef.current?.focus();
  }, []);
  const tone = bandTone(block.live.band);
  return (
    <>
      <KpiCell
        label={LABEL}
        title={TITLE}
        {...(tone === "up" || tone === "down" ? { accent: tone } : {})}
        tag={
          <span className="scorecard__tags">
            <AgeTag view={view} />
            <span className="scorecard__asof num" title="正式值的时刻；每 4 小时一个">
              {fmtTime(block.as_of_ms)}
            </span>
          </span>
        }
        value={<Value block={block} />}
        sub={
          <>
            <Details block={block} />
            <button
              ref={openRef}
              type="button"
              className="btn btn--mini scorecard__open"
              aria-haspopup="dialog"
              onClick={() => {
                setOpen(true);
              }}
            >
              口径与局限
            </button>
          </>
        }
      />
      {/* 挂到 body 上：抽屉不该继承 KPI 格子里的字号与换行规则。 */}
      {open ? createPortal(<ScoreDrawer block={block} onClose={close} />, document.body) : null}
    </>
  );
}

/** 还没有数据：没推送过、加载失败（可重试）、加载中。 */
function EmptyKpi({ view }: { readonly view: ScoreBlockView }) {
  const { blockStore } = useServices();
  const replaying = useReplaying();
  const { status, error, refreshing } = view.state;
  if (status === "error") {
    return (
      <KpiCell
        label={LABEL}
        title={TITLE}
        value={DASH}
        sub={
          <>
            <span role="status">加载失败：{error ?? "未知错误"}</span>
            <button
              type="button"
              className="btn btn--mini"
              disabled={refreshing}
              onClick={() => {
                void blockStore.refresh("score");
              }}
            >
              重试
            </button>
          </>
        }
      />
    );
  }
  const missing = replaying ? "该时刻没有评分的快照" : "暂无数据：计算节点还没有推送过评分";
  const text = status === "no_data" ? missing : "正在加载评分…";
  return <KpiCell label={LABEL} title={TITLE} value={DASH} sub={<span role="status">{text}</span>} />;
}

/** KPI 条里的评分卡：分数、分档、版本状态、覆盖率、近 30 日区间、小时预览与拥挤提示。订阅 score 块。 */
export function ScoreKpi() {
  const view = useScoreView();
  return view.payload === null ? <EmptyKpi view={view} /> : <LoadedKpi block={view.payload} view={view} />;
}
