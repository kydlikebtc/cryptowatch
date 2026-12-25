import { InfoTip } from "../../components/InfoTip.tsx";
import { Num } from "../../components/Num.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { SpotRow, Wall, Zone } from "../../contract/index.ts";
import { fmtPct, fmtUsdM, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtBtc, fmtLevel } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { SameWindowTable } from "./SameWindowTable.tsx";
import { venueName } from "./venues.ts";

/** 主动买卖量来自成交流，历史不足时为 null：显示「积累中」。 */
function Flow({ value, signed = true }: { readonly value: number | null; readonly signed?: boolean }) {
  if (value === null) return <span className="tone-na">{ACCUMULATING}</span>;
  return <Num tone={signed ? toneOf(value) : "flat"}>{fmtBtc(value, { signed })}</Num>;
}

function Stat({ label, children, title }: { readonly label: string; readonly children: React.ReactNode; readonly title?: string }) {
  return (
    <div className="stat" title={title}>
      <dt className="stat__label">
        <InfoTip text={title}>{label}</InfoTip>
      </dt>
      <dd className="stat__value">{children}</dd>
    </div>
  );
}

function ZoneList({ title, zones }: { readonly title: string; readonly zones: readonly Zone[] }) {
  return (
    <div className="spot__list">
      <h4 className="spot__h">{title}</h4>
      {zones.length === 0 ? (
        <p className="tone-na">{ACCUMULATING}</p>
      ) : (
        <ul>
          {zones.map((zone) => (
            <li key={`${zone.lo}-${zone.hi}`} className="spot__row">
              <span className="num">
                {fmtLevel(zone.lo)}–{fmtLevel(zone.hi)}
              </span>
              <span className={zone.side === "buy" ? "tone-up" : "tone-down"}>
                {zone.side === "buy" ? "净买" : "净卖"}
              </span>
              <Num tone={toneOf(zone.net_btc)}>{fmtBtc(zone.net_btc, { signed: true })}</Num>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** 这次订单簿实际覆盖到哪。没有范围又没有墙是没取到订单簿，不多说；旧快照有墙但没存范围。 */
function WallRange({ walls, coveredPct }: { readonly walls: readonly Wall[]; readonly coveredPct: number | null }) {
  if (coveredPct === null) return walls.length === 0 ? null : <span> 范围未知</span>;
  return (
    <span title="这次取到的订单簿从现价往上、往下各能看多远，取较近的一侧；更远处有没有大单不知道">
      {" "}
      本次只看到 ±{fmtPct(coveredPct, { signed: false })}
    </span>
  );
}

function WallList({ walls, coveredPct }: { readonly walls: readonly Wall[]; readonly coveredPct: number | null }) {
  return (
    <div className="spot__list spot__list--walls">
      <h4 className="spot__h">
        挂单墙
        <WallRange walls={walls} coveredPct={coveredPct} />
      </h4>
      {walls.length === 0 ? (
        <p className="tone-na">—</p>
      ) : (
        <ul>
          {walls.map((wall) => (
            <li key={`${wall.side}-${wall.price}`} className="spot__row">
              <span className={wall.side === "ask" ? "tone-down" : "tone-up"}>{wall.side === "ask" ? "卖" : "买"}</span>
              <span className="num">{fmtLevel(wall.price)}</span>
              <span className="num">
                {fmtBtc(wall.btc)} · {fmtUsdM(wall.usd_m)}
              </span>
              <span
                className={`wall__tag wall__tag--${wall.persistence}`}
                title={wall.persistence === "stable" ? "上一轮同一价位的挂单不少于本轮的一成" : "本轮新出现"}
              >
                {wall.persistence === "stable" ? "持续" : "新"}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SpotVenue({ row }: { readonly row: SpotRow }) {
  return (
    <section className="spot__venue" aria-label={`${venueName(row.venue)} 现货`}>
      <h3 className="spot__name">{venueName(row.venue)}</h3>
      <dl className="stats">
        <Stat label="24h 净买入">
          <Flow value={row.net_24h_btc} />
        </Stat>
        <Stat label="主动买 / 卖">
          <Flow value={row.buy_24h_btc} signed={false} /> / <Flow value={row.sell_24h_btc} signed={false} />
        </Stat>
        <Stat label="7 日基线" title="近 7 天里数据完整的小时，平均每小时净量 × 24">
          <Flow value={row.base_7d_btc} />
        </Stat>
        <Stat label="30 日基线" title="近 30 天里数据完整的小时，平均每小时净量 × 24">
          <Flow value={row.base_30d_btc} />
        </Stat>
        <Stat label="速率 1h / 4h / 24h" title="主动净买入速率，BTC / 小时">
          <Flow value={row.rate_1h} /> / <Flow value={row.rate_4h} /> / <Flow value={row.rate_24h} />
        </Stat>
      </dl>
      <div className="spot__lists">
        <ZoneList title="24h 集中区" zones={row.zones_24h} />
        <ZoneList title="72h 集中区" zones={row.zones_72h} />
        <WallList walls={row.walls} coveredPct={row.wall_covered_pct} />
      </div>
    </section>
  );
}

const EVEN_PCT = APP_CONFIG.terminal.sameWindow.evenShare * 100;

/** 现货主动净买卖卡：订阅 derivatives 块。 */
export function SpotCard() {
  return (
    <BlockPanel
      name="derivatives"
      card="spot"
      title="现货主动净买卖"
      note={(block) =>
        `单位 BTC。净买入 = 主动买 − 主动卖；「同一时段」里净买入不到成交量的 ${EVEN_PCT}% 算买卖差不多（自定基线）。集中区 = 等宽价格桶内主动净量绝对值前三；挂单墙 = 现价附近按固定价位聚合的挂单量，买卖两侧各取前三（桶宽与范围为自定基线，规则 ${block.rule_version}）；买墙标在桶的下沿、卖墙标在桶的上沿；「持续」= 上一轮订单簿同一价位的挂单不少于本轮的一成，否则记「新」；订单簿过期时不显示挂单墙。Coinbase 溢价要求两所现货价时间对齐，否则留空。Coinbase 的买卖量来自实时成交流，断线缺的分钟会用公开逐笔成交补回，补齐之前显示「积累中」。`
      }
    >
      {(block) => (
        <div className="spot">
          <SameWindowTable windows={block.flow_windows} />
          {block.spot.map((row) => (
            <SpotVenue key={row.venue} row={row} />
          ))}
        </div>
      )}
    </BlockPanel>
  );
}
