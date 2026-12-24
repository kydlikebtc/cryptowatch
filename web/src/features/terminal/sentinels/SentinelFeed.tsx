import { useNow } from "../../../app/hooks.ts";
import { usePersistedState } from "../../../app/usePersistedState.ts";
import { APP_CONFIG } from "../../../config.ts";
import { MAX_BLOCK_EVENTS, MAX_IMPORTANT_EVENTS } from "../../../contract/index.ts";
import type { CatCount, SentinelEvent } from "../../../contract/index.ts";
import { useAlertOutput } from "../../alerts/alertOutputContext.ts";
import { AlertSwitches } from "../../alerts/AlertSwitches.tsx";
import { SentinelStatsHost } from "../../sentinel-stats/SentinelStatsHost.tsx";
import { MarketChainPanel } from "../MarketChainPanel.tsx";
import { mergeSentinels } from "./mergeSentinels.ts";
import type { MergedSentinels } from "./mergeSentinels.ts";
import { DEFAULT_FILTER, FILTER_KEY, FeedFilterSchema, clearHidden, hiddenText, toggleCat } from "./sentinelFilter.ts";
import type { FeedFilter } from "./sentinelFilter.ts";
import { useFreshSentinels } from "./sentinelFreshContext.ts";
import { ImportantHint, SentinelList } from "./SentinelList.tsx";
import { SEVERITY_TEXT, filterEvents } from "./sentinelModel.ts";
import { CatFilter, DirFilterBar, ViewSwitch } from "./SentinelToolbar.tsx";

/** 重要清单从哪一级收起，由服务端定（契约 1.1：warn 及以上）。 */
const IMPORTANT_TEXT = SEVERITY_TEXT.warn;
const MIN_SEVERITY_TEXT = SEVERITY_TEXT[APP_CONFIG.terminal.sentinels.alertMinSeverity];
/** 低于这个严重度的事件只高亮、不提醒；到价提醒也用这两个开关。 */
const SOUND_TITLE = `「${MIN_SEVERITY_TEXT}」及以上的新事件到达、或到价提醒触发时响一声，在哪个页面都响；开着几个标签页时只有一个响。`;
const NOTIFY_TITLE = `「${MIN_SEVERITY_TEXT}」及以上的新事件到达、或到价提醒触发时弹系统通知，在哪个页面都弹。打开时浏览器会询问是否允许，并弹一条样例。`;

/** 把各类别的数字换成「这份清单里有几条」。 */
function countIn(events: readonly SentinelEvent[], counts: readonly CatCount[]): readonly CatCount[] {
  return counts.map((count) => ({ ...count, n: events.filter((event) => event.cat === count.cat).length }));
}

interface FilterBarProps {
  readonly feed: MergedSentinels;
  readonly filter: FeedFilter;
  readonly onChange: (change: (filter: FeedFilter) => FeedFilter) => void;
}

/** 看哪个列表、类别与方向；藏了东西时写明并给一键恢复。 */
function FilterBar({ feed, filter, onChange }: FilterBarProps) {
  const { important } = feed;
  const byList = filter.view === "important" && important !== null;
  const hidden = hiddenText(filter);
  return (
    <>
      <div className="sfeed__bar">
        <ViewSwitch
          value={filter.view}
          recentN={feed.events.length}
          importantN={important?.total ?? null}
          onChange={(view) => {
            onChange((prev) => ({ ...prev, view }));
          }}
        />
        <DirFilterBar
          value={filter.dir}
          onChange={(dir) => {
            onChange((prev) => ({ ...prev, dir }));
          }}
        />
      </div>
      <CatFilter
        counts={byList ? countIn(important.events, feed.counts_24h) : feed.counts_24h}
        countOf={byList ? "这份清单里" : "近 24 小时"}
        off={filter.offCats}
        onToggle={(cat) => {
          onChange((prev) => toggleCat(prev, cat));
        }}
      />
      {hidden === null ? null : (
        <p className="sfeed__hint">
          {hidden}
          <button
            type="button"
            className="btn btn--mini"
            onClick={() => {
              onChange(clearHidden);
            }}
          >
            全部显示
          </button>
        </p>
      )}
    </>
  );
}

function FeedBody({ feed }: { readonly feed: MergedSentinels }) {
  const { message } = useAlertOutput();
  const fresh = useFreshSentinels();
  const [filter, setFilter] = usePersistedState<FeedFilter>(FILTER_KEY, FeedFilterSchema, DEFAULT_FILTER);
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { view, offCats, dir } = filter;
  const list = view === "recent" ? feed.events : (feed.important?.events ?? null);
  const shown = filterEvents(list ?? [], new Set(offCats), dir);
  return (
    <SentinelStatsHost className="sfeed" nowMs={nowMs}>
      <FilterBar feed={feed} filter={filter} onChange={setFilter} />
      <div className="sfeed__bar">
        <span className="sfeed__meta num" data-testid="sentinel-meta">
          {list === null ? "—" : `显示 ${shown.length} / ${list.length} 条`}
        </span>
        <AlertSwitches label="新事件提醒" soundTitle={SOUND_TITLE} notifyTitle={NOTIFY_TITLE} />
      </div>
      {message === null ? null : (
        <p className="sfeed__msg" role="status">
          {message}
        </p>
      )}
      {view === "important" && feed.important !== null ? <ImportantHint list={feed.important} /> : null}
      <SentinelList feed={feed} view={view} events={list ?? []} shown={shown} fresh={fresh} nowMs={nowMs} />
    </SentinelStatsHost>
  );
}

/** 哨兵流的口径小字；ruleVersions 是在场各块的规则版本。 */
function noteText({ ruleVersions }: MergedSentinels): string {
  const { highlightMs, freshMaxAgeMs } = APP_CONFIG.terminal.sentinels;
  return `触发条件与严重度为自定基线（${ruleVersions.join("、")}）；类别后的数字是近 24 小时的事件数。「最近」里行情侧与链上侧各只保留最近 ${MAX_BLOCK_EVENTS} 条；「重要」是近 24 小时「${IMPORTANT_TEXT}」及以上的事件，每侧最多列 ${MAX_IMPORTANT_EVENTS} 条，不会被提示类事件挤掉。新事件高亮 ${highlightMs / 1000} 秒；提示音与通知只对「${MIN_SEVERITY_TEXT}」及以上的事件生效，打开后在本站任何页面都提醒，但网页要开着；打开网页时已在列表里的、以及发生超过 ${freshMaxAgeMs / 60_000} 分钟才出现的事件（服务重启后补算出来的历史事件）不高亮也不提醒。每小时上限按严重度分开计：提示类刷屏不会挤掉告警；同一规则的冷却按方向分开计。`;
}

/**
 * 哨兵流：行情侧（sentinels）与链上侧（chain_sentinels）两路事件合成一条，可看最近的或近 24 小时重要的，
 * 按类别 / 方向筛选。新事件的判定与提醒在 SentinelAlertsProvider，这里只负责显示。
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
