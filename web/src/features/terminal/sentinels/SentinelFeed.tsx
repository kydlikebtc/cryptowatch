import { useState } from "react";

import { useNow } from "../../../app/hooks.ts";
import { StateView } from "../../../components/StateView.tsx";
import { APP_CONFIG } from "../../../config.ts";
import type { SentinelCat, SentinelEvent } from "../../../contract/index.ts";
import { SentinelStatsHost } from "../../sentinel-stats/SentinelStatsHost.tsx";
import { MarketChainPanel } from "../MarketChainPanel.tsx";
import { mergeSentinels } from "./mergeSentinels.ts";
import type { MergedSentinels } from "./mergeSentinels.ts";
import { SentinelItem } from "./SentinelItem.tsx";
import { SEVERITY_TEXT, filterEvents } from "./sentinelModel.ts";
import type { DirFilter } from "./sentinelModel.ts";
import { AlertSwitches, CatFilter, DirFilterBar } from "./SentinelToolbar.tsx";
import { useSentinelAlerts } from "./useSentinelAlerts.ts";
import { useSentinelWatch } from "./useSentinelWatch.ts";

const MIN_SEVERITY_TEXT = SEVERITY_TEXT[APP_CONFIG.terminal.sentinels.alertMinSeverity];

function toggled(set: ReadonlySet<SentinelCat>, cat: SentinelCat): ReadonlySet<SentinelCat> {
  const next = new Set(set);
  if (!next.delete(cat)) next.add(cat);
  return next;
}

interface EventListProps {
  readonly feed: MergedSentinels;
  readonly shown: readonly SentinelEvent[];
  readonly fresh: ReadonlySet<string>;
  readonly nowMs: number;
}

function EventList({ feed, shown, fresh, nowMs }: EventListProps) {
  const names = new Map(feed.counts_24h.map((count) => [count.cat, count.name]));
  if (feed.events.length === 0) {
    return <StateView kind="empty" title="还没有哨兵事件" detail="规则触发后会出现在这里，最新的排最前。" />;
  }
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

function FeedBody({ feed }: { readonly feed: MergedSentinels }) {
  const alerts = useSentinelAlerts();
  const fresh = useSentinelWatch(alerts.fire);
  const [offCats, setOffCats] = useState<ReadonlySet<SentinelCat>>(new Set());
  const [dir, setDir] = useState<DirFilter>("all");
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const shown = filterEvents(feed.events, offCats, dir);
  return (
    <SentinelStatsHost className="sfeed" nowMs={nowMs}>
      <div className="sfeed__bar">
        <CatFilter
          counts={feed.counts_24h}
          off={offCats}
          onToggle={(cat) => {
            setOffCats((prev) => toggled(prev, cat));
          }}
        />
        <DirFilterBar value={dir} onChange={setDir} />
      </div>
      <div className="sfeed__bar">
        <span className="sfeed__meta num" data-testid="sentinel-meta">
          显示 {shown.length} / {feed.events.length} 条
        </span>
        <AlertSwitches sound={alerts.sound} notify={alerts.notify} minSeverityText={MIN_SEVERITY_TEXT} />
      </div>
      {alerts.message === null ? null : (
        <p className="sfeed__msg" role="status">
          {alerts.message}
        </p>
      )}
      <EventList feed={feed} shown={shown} fresh={fresh} nowMs={nowMs} />
    </SentinelStatsHost>
  );
}

/** 哨兵流的口径小字；ruleVersions 是在场各块的规则版本。 */
function noteText({ ruleVersions }: MergedSentinels): string {
  const { highlightMs, freshMaxAgeMs } = APP_CONFIG.terminal.sentinels;
  return `触发条件与严重度为自定基线（${ruleVersions.join("、")}）；类别后的数字是近 24 小时的事件数，列表里行情侧与链上侧各只保留最近 40 条。新事件高亮 ${highlightMs / 1000} 秒；提示音与通知只对「${MIN_SEVERITY_TEXT}」及以上的事件生效，且只在本页打开时工作；进入本页时已在列表里的、以及发生超过 ${freshMaxAgeMs / 60_000} 分钟才出现的事件（服务重启后补算出来的历史事件）不高亮也不提醒。每小时上限按严重度分开计：提示类刷屏不会挤掉告警；同一规则的冷却按方向分开计。`;
}

/**
 * 哨兵流：行情侧（sentinels）与链上侧（chain_sentinels）两路事件合成一条，按类别 / 方向筛选，
 * 新事件高亮，可选提示音与浏览器通知。
 */
export function SentinelFeed() {
  return (
    <MarketChainPanel
      market="sentinels"
      chain="chain_sentinels"
      card="sentinels"
      title="哨兵"
      className="panel--sentinels"
      merge={mergeSentinels}
      staleHint="这一侧的新事件可能还没到。"
      note={noteText}
    >
      {(feed) => <FeedBody feed={feed} />}
    </MarketChainPanel>
  );
}
