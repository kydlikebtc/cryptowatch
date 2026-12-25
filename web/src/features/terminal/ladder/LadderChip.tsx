import type { ReactNode } from "react";

import type { LadderItem } from "../../../contract/index.ts";
import { fmtAge, fmtDateTime } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { LevelAlert } from "../../price-alerts/LevelAlert.tsx";
import { dirText } from "../dir.ts";
import { DirMark } from "../DirMark.tsx";
import { ladderAmountText } from "./amount.ts";
import type { CategoryStyle } from "./categories.ts";
import type { LadderEntry } from "./layout.ts";

const SIDE_TEXT: Readonly<Record<LadderItem["side"], string>> = {
  support: "支撑",
  resistance: "阻力",
  neutral: "中性",
};
/** 时刻不是「发生时刻」的类别（id 与服务端规则里的一致）：拐点是确认那一刻，大户强平是轮询发现那一刻。 */
const TIME_LABEL: Readonly<Record<string, string>> = { pivot: "确认时间", hl_liq_past: "发现时间" };

const STRENGTH_TEXT: Readonly<Record<LadderItem["strength"], string>> = { high: "强", med: "中" };

export interface ChipHandlers {
  readonly onHover: (id: string | null) => void;
  readonly onToggle: (id: string) => void;
}

export interface LadderChipProps extends ChipHandlers {
  readonly entry: LadderEntry;
  /** 所属类别：名字、色标，以及是不是推算类、数据是否过期。 */
  readonly cat: CategoryStyle;
  readonly open: boolean;
  /** 用来算已发生条目「距今多久」。 */
  readonly nowMs: number;
}

/** 读屏用的完整描述；已发生的条目带上方向与距今多久，来源过期的在末尾说明。 */
function chipLabel(item: LadderItem, cat: CategoryStyle, nowMs: number): string {
  const parts = [item.label, fmtLevel(item.price), cat.name, SIDE_TEXT[item.side]];
  if (item.dir !== null) parts.push(dirText(item.dir, "bias"));
  if (item.time_ms !== null) parts.push(fmtAge(nowMs - item.time_ms));
  if (cat.stale) parts.push("数据过期");
  return parts.join("，");
}

function chipClass(item: LadderItem, { color, estimate, stale }: CategoryStyle, open: boolean): string {
  const flags = `${estimate ? " lchip--est" : ""}${stale ? " lchip--stale" : ""}${open ? " is-open" : ""}`;
  return `lchip lchip--${item.side} lchip--${item.strength} lcat--${color}${flags}`;
}

/** 梯度图上的一个条目。悬停 / 聚焦显示明细，点击固定（触屏用）。 */
export function LadderChip({ entry, cat, open, nowMs, onHover, onToggle }: LadderChipProps) {
  const { id, item } = entry;
  return (
    <button
      type="button"
      className={chipClass(item, cat, open)}
      aria-expanded={open}
      aria-label={chipLabel(item, cat, nowMs)}
      onMouseEnter={() => {
        onHover(id);
      }}
      onMouseLeave={() => {
        onHover(null);
      }}
      onFocus={() => {
        onHover(id);
      }}
      onBlur={() => {
        onHover(null);
      }}
      onClick={() => {
        onToggle(id);
      }}
    >
      <span className="lchip__mark" aria-hidden="true" />
      {item.dir === null ? null : <DirMark dir={item.dir} />}
      <span className="lchip__label">{item.label}</span>
      <span className="lchip__px num">{fmtLevel(item.price)}</span>
      {item.amount_m === null ? null : <span className="lchip__amt num">{ladderAmountText(item.cat, item.amount_m)}</span>}
      {item.time_ms === null ? null : <span className="lchip__age">{fmtAge(nowMs - item.time_ms)}</span>}
    </button>
  );
}

function DetailRow({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export interface LadderDetailProps {
  readonly item: LadderItem;
  readonly catName: string;
  readonly nowMs: number;
  /** 点击固定着：这时才能把鼠标移进来，下面多一行「到价提醒」。 */
  readonly pinned: boolean;
}

/** 条目明细浮层；固定时可以就地设到价提醒。 */
export function LadderDetail({ pinned, ...detail }: LadderDetailProps) {
  return (
    <div className={pinned ? "ldetail ldetail--pinned" : "ldetail"}>
      <DetailTip {...detail} />
      {pinned ? <LevelAlert price={detail.item.price} label={detail.item.label} /> : null}
    </div>
  );
}

/** 价位、类别、性质、（已发生的）发生时间与方向，以及服务端给的键值对。 */
function DetailTip({ item, catName, nowMs }: Omit<LadderDetailProps, "pinned">) {
  return (
    <div className="ldetail__tip" role="tooltip">
      <div className="ldetail__head">
        <strong>{item.label}</strong>
        <span className="num">{fmtLevel(item.price)}</span>
      </div>
      <dl className="ldetail__kv">
        <DetailRow label="类别">
          {catName}
          {item.detail ? ` · ${item.detail}` : ""}
        </DetailRow>
        <DetailRow label="性质">
          {SIDE_TEXT[item.side]} · 强度{STRENGTH_TEXT[item.strength]} · 优先级 {item.priority}
        </DetailRow>
        {item.time_ms === null ? null : (
          <DetailRow label={TIME_LABEL[item.cat] ?? "发生时间"}>
            <span className="num">{fmtDateTime(item.time_ms)}</span> · {fmtAge(nowMs - item.time_ms)}
          </DetailRow>
        )}
        {item.dir === null ? null : (
          <DetailRow label="方向">
            {dirText(item.dir, "bias")}
            {item.dir === 0 ? "" : ` / ${dirText(item.dir, "move")}`}
          </DetailRow>
        )}
        {item.amount_m === null ? null : (
          <DetailRow label="名义金额">
            <span className="num">{ladderAmountText(item.cat, item.amount_m)}</span>
          </DetailRow>
        )}
        {item.kv.map(([key, value]) => (
          <DetailRow key={key} label={key}>
            {value}
          </DetailRow>
        ))}
      </dl>
    </div>
  );
}
