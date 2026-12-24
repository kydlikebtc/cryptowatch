import { Fragment } from "react";

import type { LivePrice } from "../../../app/hooks.ts";
import { Pct } from "../../../components/Num.tsx";
import { fmtPrice } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { PriceSourceTag } from "../PriceKpi.tsx";
import type { CategoryStyle } from "./categories.ts";
import { LadderChip, LadderDetail } from "./LadderChip.tsx";
import type { ChipHandlers } from "./LadderChip.tsx";
import type { LadderBucketRow, LadderCell, LadderRow } from "./layout.ts";

export interface RowContext extends ChipHandlers {
  readonly categories: readonly CategoryStyle[];
  /** 当前显示明细的条目 id。 */
  readonly openId: string | null;
  /** 点击固定着的条目 id：只有它的明细里放能点的东西。 */
  readonly pinnedId: string | null;
  readonly step: number;
  /** 是否画「已发生」一列（ladder-1.0 的 payload 没有这一侧，不画）。 */
  readonly hasPast: boolean;
  /** 用来算已发生条目「距今多久」。 */
  readonly nowMs: number;
  readonly live: LivePrice;
  readonly hasSnapshot: boolean;
}

/** 条目所属的类别；契约保证存在，真缺了就用类别 id 当名字，条目照画。 */
function catOf(categories: readonly CategoryStyle[], id: string): CategoryStyle {
  const known = categories.find((category) => category.id === id);
  return known ?? { id, name: id, side: "upcoming", color: 0, estimate: false, stale: false };
}

function Cell({ cell, side, ctx }: { readonly cell: LadderCell; readonly side: "upcoming" | "past"; readonly ctx: RowContext }) {
  return (
    <div className={`lrow__cell lrow__cell--${side}`}>
      {cell.shown.map((entry) => {
        const cat = catOf(ctx.categories, entry.item.cat);
        const open = entry.id === ctx.openId;
        // 明细浮层紧跟在自己的条目后面：用键盘时下一个就能走到里面的按钮。
        return (
          <Fragment key={entry.id}>
            <LadderChip
              entry={entry}
              cat={cat}
              open={open}
              nowMs={ctx.nowMs}
              onHover={ctx.onHover}
              onToggle={ctx.onToggle}
            />
            {open ? (
              <LadderDetail
                item={entry.item}
                catName={cat.name}
                nowMs={ctx.nowMs}
                pinned={entry.id === ctx.pinnedId}
              />
            ) : null}
          </Fragment>
        );
      })}
      {cell.hidden > 0 ? (
        <span className="lrow__more" title="受每档每侧条数上限限制，优先级较低的条目被折叠">
          +{cell.hidden}
        </span>
      ) : null}
    </div>
  );
}

function BucketRow({ row, ctx }: { readonly row: LadderBucketRow; readonly ctx: RowContext }) {
  return (
    <li className={`lrow lrow--bucket lrow--${row.zone}`} data-testid="ladder-bucket">
      {ctx.hasPast ? <Cell cell={row.past} side="past" ctx={ctx} /> : null}
      <div className="lrow__axis" title={`${fmtLevel(row.lo)} – ${fmtLevel(row.hi)}`}>
        <span className="lrow__px num">{fmtLevel(row.lo)}</span>
        <span className="lrow__dist">
          {row.containsPrice ? <span className="lrow__here">现价档</span> : <Pct value={row.distPct} />}
        </span>
      </div>
      <Cell cell={row.upcoming} side="upcoming" ctx={ctx} />
    </li>
  );
}

function PriceRow({ price, ctx }: { readonly price: number; readonly ctx: RowContext }) {
  return (
    <li className={`lrow lrow--price lrow--price-${ctx.live.freshness}`} data-testid="ladder-price-row">
      <span className="lrow__now">现价</span>
      <span className="lrow__nowpx num">{fmtPrice(price)}</span>
      <PriceSourceTag live={ctx.live} hasSnapshot={ctx.hasSnapshot} />
    </li>
  );
}

function GapRow({ skipped, step }: { readonly skipped: number; readonly step: number }) {
  return (
    <li className="lrow lrow--gap" aria-label={`跳过 ${skipped} 个空档`}>
      <span aria-hidden="true">⋯</span> 空 {skipped} 档 · {fmtLevel(skipped * step)} 美元
    </li>
  );
}

/** 梯度图的行：价格桶、现价行、压缩的空档。 */
export function LadderRows({ rows, ctx }: { readonly rows: readonly LadderRow[]; readonly ctx: RowContext }) {
  return (
    <ol className={ctx.hasPast ? "ladder__rows ladder__rows--past" : "ladder__rows"}>
      {rows.map((row) => {
        if (row.kind === "price") return <PriceRow key={row.key} price={row.price} ctx={ctx} />;
        if (row.kind === "gap") return <GapRow key={row.key} skipped={row.skipped} step={ctx.step} />;
        return <BucketRow key={row.key} row={row} ctx={ctx} />;
      })}
    </ol>
  );
}
