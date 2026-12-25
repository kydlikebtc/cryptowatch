import type { EntrySide, HlEntryGap, HlEntryStats, PanoramaView } from "../../../contract/index.ts";
import { fmtDateTime, fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel } from "../../../lib/formatMarket.ts";
import { priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";

/** 被追踪地址的加仓均价线与文字（纯函数）。 */

export const ENTRY_BASIS = "实测，只含被追踪地址，按窗口内加仓算，不扣之后的减仓；断线与停机期间的加仓没有计入，加仓量是下限";

const SIDES = [
  { side: "long", name: "多头" },
  { side: "short", name: "空头" },
] as const;
type Side = (typeof SIDES)[number]["side"];

export interface EntryLine {
  readonly side: Side;
  readonly y: number;
  readonly labelY: number;
  readonly text: string;
}

/** 标签在线的上方 / 下方各离多远（基线位置）；离上沿太近就改放下方。 */
const LABEL_ABOVE = -4;
const LABEL_BELOW = 13;
const LABEL_ROOM = 14;

function lineText(name: string, row: EntrySide): string {
  return `${name}加仓均价 ${fmtLevel(row.avg_px)} · 被套 ${fmtUsdM(row.trapped_usd_m)}`;
}

/** 视野内的均价线。两条都有时价高的标签在上、价低的在下，挨得再近也不叠字。 */
export function entryLines(stats: HlEntryStats | null, domain: Span, rect: Rect): readonly EntryLine[] {
  if (stats === null) return [];
  const rows = SIDES.flatMap(({ side, name }) => {
    const row = stats[side];
    return row === null || row.avg_px <= domain.lo || row.avg_px >= domain.hi ? [] : [{ side, name, row }];
  });
  return rows.map(({ side, name, row }, index) => {
    const y = priceToY(row.avg_px, domain, rect);
    const other = rows[1 - index]?.row.avg_px;
    const isLower = other !== undefined && (row.avg_px < other || (row.avg_px === other && index === 1));
    const below = isLower || y - rect.y < LABEL_ROOM;
    return { side, y, labelY: y + (below ? LABEL_BELOW : LABEL_ABOVE), text: lineText(name, row) };
  });
}

function sideText(name: string, row: EntrySide | null, floor: number | null): string {
  if (row === null) return `${name}${floor === null ? "户数不足" : `不足 ${floor} 户`}，不给均价`;
  return `${name}均价 ${fmtLevel(row.avg_px)}（${row.n} 户，加仓 ${fmtBtc(row.add_btc)} BTC，被套 ${fmtUsdM(row.trapped_usd_m)}）`;
}

const GAP_TEXT: Readonly<Record<HlEntryGap, string>> = {
  source_off: "这个视图没有：HL 数据源已停用",
  mark_stale: "这个视图没有：当时取不到新鲜的 HL 标记价，算不出被套金额",
  few_addresses: "这个视图没有：时间窗内加过仓的被追踪地址，两侧户数都不足",
};

/** 统计实际从何时起。追踪开始得比视图左边界晚，均价就只代表后面那一段；旧快照不知道起点，不写。 */
function sinceText({ since_ms: since }: HlEntryStats, startMs: number): readonly string[] {
  if (since === null) return [];
  return [since > startMs ? `统计从 ${fmtDateTime(since)} 起，再往前没有被追踪的成交` : "统计从时间窗起点算起"];
}

/** 图例与文字摘要里的两侧读数与统计的起点，或者没有这项统计的原因；线在视野外时靠它读数。 */
export function entryText(view: Pick<PanoramaView, "hl_entry" | "hl_entry_gap" | "start_ms">): string {
  const { hl_entry: stats, hl_entry_gap: gap } = view;
  if (stats === null) return gap === null ? "这份数据没有带这项统计" : GAP_TEXT[gap];
  const sides = SIDES.map(({ side, name }) => sideText(name, stats[side], stats.min_addresses));
  return [...sides, ...sinceText(stats, view.start_ms)].join("；");
}
