import type { EntrySide, HlEntryStats } from "../../../contract/index.ts";
import { fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel } from "../../../lib/formatMarket.ts";
import { priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";

/** 被追踪地址的加仓均价线与文字（纯函数）。 */

export const ENTRY_BASIS = "实测，只含被追踪地址，按窗口内加仓算，不扣之后的减仓";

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

function sideText(name: string, row: EntrySide | null): string {
  if (row === null) return `${name}户数不足，不给均价`;
  return `${name}均价 ${fmtLevel(row.avg_px)}（${row.n} 户，加仓 ${fmtBtc(row.add_btc)} BTC，被套 ${fmtUsdM(row.trapped_usd_m)}）`;
}

/** 图例与文字摘要里的两侧读数；线在视野外时靠它读数。 */
export function entryText(stats: HlEntryStats | null): string {
  if (stats === null) return "这个视图没有：加过仓的户数不足，或当时没有这项统计";
  return SIDES.map(({ side, name }) => sideText(name, stats[side])).join("；");
}
