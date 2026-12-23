import type { BatchSide } from "../../../contract/index.ts";
import { SIDE_SHORT } from "../text.ts";

/** 多 / 空的小方块标签：颜色之外写着字，方向不明写「?」。 */
export function SideTag({ side }: { readonly side: BatchSide }) {
  if (side === "unknown") {
    return (
      <span className="cside cside--unknown" title="方向不明：价格与主动买卖量反向，或缺买卖量">
        ?
      </span>
    );
  }
  return <span className={`cside cside--${side}`}>{SIDE_SHORT[side]}</span>;
}
