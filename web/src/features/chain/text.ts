import type { CexVenue, Dir3, MoveAction, PositionSide, UnavailableItem } from "../../contract/index.ts";
import { venueName } from "../terminal/venues.ts";

/** 链上持仓层各卡共用的用词。全部是纯函数与常量。 */

export const SIDE_TEXT: Readonly<Record<PositionSide, string>> = { long: "多头", short: "空头" };
/** 紧凑场合用的单字。 */
export const SIDE_SHORT: Readonly<Record<PositionSide, string>> = { long: "多", short: "空" };

const ACTION_TEXT: Readonly<Record<MoveAction, string>> = {
  open: "开",
  add: "加",
  reduce: "减",
  close: "平",
  flip: "反手做",
};

/** 动作 + 方向：开多 / 加空 / 平多 / 反手做多。平仓的方向是被平掉的方向。 */
export function moveText(action: MoveAction, side: PositionSide): string {
  return `${ACTION_TEXT[action]}${SIDE_SHORT[side]}`;
}

/** 动作的买卖方向：开多、加多、减空、平空都是买入（1），反之为卖出（−1）。 */
export function moveDir(action: MoveAction, side: PositionSide): Dir3 {
  const opening = action === "open" || action === "add" || action === "flip";
  return opening === (side === "long") ? 1 : -1;
}

/** 某个场所被配置剔除的原因；没有剔除返回 null。 */
export function venueDisabledReason(items: readonly UnavailableItem[], venue: CexVenue): string | null {
  return items.find((item) => item.id === `venue_disabled:${venue}`)?.reason ?? null;
}

/** 某个场所启用着、但数据断更的原因；没有断更返回 null。 */
export function venueStaleReason(items: readonly UnavailableItem[], venue: CexVenue): string | null {
  return items.find((item) => item.id === `venue_stale:${venue}`)?.reason ?? null;
}

export function venueList(venues: readonly CexVenue[]): string {
  return venues.map(venueName).join("、");
}
