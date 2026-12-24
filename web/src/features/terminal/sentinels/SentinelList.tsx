import { StateView } from "../../../components/StateView.tsx";
import type { SentinelEvent } from "../../../contract/index.ts";
import { SIDE_TEXT } from "../sides.ts";
import type { ImportantList, MergedSentinels } from "./mergeSentinels.ts";
import type { FeedView } from "./sentinelFilter.ts";
import { SentinelItem } from "./SentinelItem.tsx";

/** 重要清单上方的说明：缺哪一侧、有没有列全；都齐全时不显示。 */
export function ImportantHint({ list }: { readonly list: ImportantList }) {
  const [missing] = list.unknown;
  const more = list.total > list.events.length;
  if (missing === undefined && !more) return null;
  return (
    <p className="sfeed__hint">
      {missing === undefined
        ? null
        : `${SIDE_TEXT[missing]}当时没有这份清单，这里只有${SIDE_TEXT[missing === "market" ? "chain" : "market"]}的。`}
      {more
        ? `近 24 小时共 ${list.total} 条，这里列出 ${list.events.length} 条：先留告警，再留最新的注意。`
        : null}
    </p>
  );
}

/** 列表本来就是空的（与筛选无关）时怎么说。 */
function EmptyList({ view, important }: { readonly view: FeedView; readonly important: ImportantList | null }) {
  if (view === "recent") {
    return <StateView kind="empty" title="还没有哨兵事件" detail="规则触发后会出现在这里，最新的排最前。" />;
  }
  if (important === null) {
    return <StateView kind="no_data" title="当时没有这份清单" detail="这份数据早于「重要」清单上线，请看「最近」。" />;
  }
  // 有一侧不知道时，只能替知道的那一侧说「没有」。
  const [missing] = important.unknown;
  const who = missing === undefined ? "" : SIDE_TEXT[missing === "market" ? "chain" : "market"];
  return <StateView kind="empty" title={`${who}近 24 小时没有重要事件`} detail="「注意」与「告警」级别的事件会列在这里。" />;
}

export interface SentinelListProps {
  readonly feed: MergedSentinels;
  readonly view: FeedView;
  /** 这个列表里的全部事件（筛选之前）。 */
  readonly events: readonly SentinelEvent[];
  readonly shown: readonly SentinelEvent[];
  readonly fresh: ReadonlySet<string>;
  readonly nowMs: number;
}

export function SentinelList({ feed, view, events, shown, fresh, nowMs }: SentinelListProps) {
  const names = new Map(feed.counts_24h.map((count) => [count.cat, count.name]));
  if (events.length === 0) return <EmptyList view={view} important={feed.important} />;
  if (shown.length === 0) return <p className="sfeed__none tone-na">当前筛选下没有事件</p>;
  return (
    <ol className="sfeed__list" aria-label="哨兵事件">
      {shown.map((event) => (
        <SentinelItem
          key={event.id}
          event={event}
          catName={names.get(event.cat) ?? event.cat}
          fresh={fresh.has(event.id)}
          nowMs={nowMs}
        />
      ))}
    </ol>
  );
}
