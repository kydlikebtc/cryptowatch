import type { FlowWindow } from "../../contract/index.ts";

/** 同一时段里现货与合约各往哪边走：买、卖、差不多。 */
export type Lean = "buy" | "sell" | "even";

/** 净量占成交量不到 `evenShare` 算差不多；净量或成交量缺一个（数据不够）就判断不了，为 null。 */
export function leanOf(net: number | null, vol: number | null, evenShare: number): Lean | null {
  if (net === null || vol === null) return null;
  if (vol <= 0 || Math.abs(net) / vol < evenShare) return "even";
  return net > 0 ? "buy" : "sell";
}

export interface WindowVerdict {
  readonly text: string;
  /** 一边买、一边卖：最值得看的情形，单独标出来。 */
  readonly opposite: boolean;
}

const VERB = { buy: "买", sell: "卖" } as const;

/** 一句话说明两边的关系；任一边数据不够时不下结论。 */
export function windowVerdict(row: FlowWindow, evenShare: number): WindowVerdict | null {
  const spot = leanOf(row.spot_net_btc, row.spot_vol_btc, evenShare);
  const perp = leanOf(row.perp_net_btc, row.perp_vol_btc, evenShare);
  if (spot === null || perp === null) return null;
  if (spot === "even" && perp === "even") return { text: "两边买卖都差不多", opposite: false };
  if (perp === "even") return { text: `只有现货在${VERB[spot as "buy" | "sell"]}`, opposite: false };
  if (spot === "even") return { text: `只有合约在${VERB[perp]}`, opposite: false };
  if (spot === perp) return { text: `两边都在${VERB[spot]}`, opposite: false };
  return { text: `现货${VERB[spot]}、合约${VERB[perp]}`, opposite: true };
}
