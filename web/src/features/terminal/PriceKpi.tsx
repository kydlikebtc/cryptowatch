import { useLivePrice } from "../../app/hooks.ts";
import type { LivePrice } from "../../app/hooks.ts";
import { InfoTip } from "../../components/InfoTip.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { MarketBlock } from "../../contract/index.ts";
import { fmtPrice, toneOf } from "../../lib/format.ts";
import { fmtLevel, fmtUsdSigned } from "../../lib/formatMarket.ts";
import { PriceAlertEntry } from "../price-alerts/PriceAlertEntry.tsx";
import { KpiCell } from "./KpiCell.tsx";

const ATR_HINT = "Wilder ATR(14)，美元";
const CB_HINT = "Coinbase 现货价 − 币安现货价";

/** 现价来源的小标记：实时 / 价格延迟 / 快照价（来自行情块）。 */
export function PriceSourceTag({ live, hasSnapshot }: { readonly live: LivePrice; readonly hasSnapshot: boolean }) {
  if (live.freshness === "live") {
    return (
      <span className="ptag ptag--live" title="经中继推送的实时价">
        实时
      </span>
    );
  }
  if (live.freshness === "delayed") {
    return (
      <span className="ptag ptag--delayed" role="status" title={`超过 ${APP_CONFIG.terminal.price.staleMs / 1000} 秒没有收到新的价格`}>
        价格延迟
      </span>
    );
  }
  if (!hasSnapshot) return null;
  return (
    <span className="ptag ptag--snap" title="还没有收到实时价，显示的是行情块生成时的价格">
      快照价
    </span>
  );
}

/** KPI 条的现价格：实时价优先，没有时退回行情块里的快照价。 */
export function PriceKpi({ block }: { readonly block: MarketBlock | null }) {
  const live = useLivePrice();
  const price = live.price ?? block?.price ?? null;
  const cb = block?.cb_premium_usd ?? null;
  return (
    <KpiCell
      label={`${block?.symbol ?? "BTC"} 现价`}
      tag={<PriceSourceTag live={live} hasSnapshot={typeof block?.price === "number"} />}
      value={<span data-testid="live-price">{fmtPrice(price)}</span>}
      sub={
        <>
          <span>
            24h <Pct value={block?.change_24h_pct ?? null} />
          </span>
          <span title={ATR_HINT}>
            <InfoTip text={ATR_HINT}>ATR</InfoTip> 1h <Num>{fmtLevel(block?.atr_1h)}</Num> · 4h <Num>{fmtLevel(block?.atr_4h)}</Num>
          </span>
          <span title={CB_HINT}>
            <InfoTip text={CB_HINT}>CB 溢价</InfoTip> <Num tone={toneOf(cb)}>{fmtUsdSigned(cb)}</Num>
          </span>
          <PriceAlertEntry />
        </>
      }
    />
  );
}
