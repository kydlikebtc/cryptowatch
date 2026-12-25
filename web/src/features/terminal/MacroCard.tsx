import "./macro/macro.css";

import { InfoTip } from "../../components/InfoTip.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { MacroEvent, MacroItem } from "../../contract/index.ts";
import { fmtDateTime } from "../../lib/format.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { MacroCalendar } from "./macro/MacroCalendar.tsx";
import { isCalendar, macroReading, offTag, showsWeekChange } from "./macro/macroModel.ts";

/** 附加明细：键值都已由计算节点格式化好，原样显示。 */
function Details({ item }: { readonly item: MacroItem }) {
  if (item.kv.length === 0) return null;
  return (
    <dl className="macro__kv">
      {item.kv.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd className="num">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** 口径小字与许可要求的署名：由数据下发，一个字都不改。 */
function FinePrint({ item }: { readonly item: MacroItem }) {
  return (
    <>
      {item.note === null ? null : <p className="macro__fine">{item.note}</p>}
      {item.attribution === null ? null : <p className="macro__fine">{item.attribution}</p>}
    </>
  );
}

const STALE_HINT = "来源没有给出新数据，显示的是上次的值";

function Title({ item }: { readonly item: MacroItem }) {
  return (
    <div className="macro__title">
      {item.title}
      {item.stale ? (
        <InfoTip text={STALE_HINT} title={STALE_HINT} className="ptag ptag--delayed">
          数据过期
        </InfoTip>
      ) : null}
    </div>
  );
}

function Available({ item }: { readonly item: MacroItem }) {
  const reading = macroReading(item);
  return (
    <li className="macro__item">
      <Title item={item} />
      <div className="macro__value">
        <Num tone={reading.tone}>{reading.text}</Num>
      </div>
      <Details item={item} />
      <div className="macro__sub">
        {showsWeekChange(item) ? (
          <span>
            7 日 <Pct value={item.change_7d_pct} />
          </span>
        ) : null}
        {item.as_of_ms === null ? null : <span className="num">截至 {fmtDateTime(item.as_of_ms)}</span>}
        {item.source === null ? null : <span>来源 {item.source}</span>}
      </div>
      <FinePrint item={item} />
    </li>
  );
}

interface EntryProps {
  readonly item: MacroItem;
  readonly events: readonly MacroEvent[];
}

/** 经济日历条目：数值与明细都由事件列表实时算出，不用条目自带的那份。 */
function Calendar({ item, events }: EntryProps) {
  return (
    <li className="macro__item">
      <Title item={item} />
      <MacroCalendar events={events} />
      <FinePrint item={item} />
    </li>
  );
}

/** 未接入 / 拉取失败的条目：明确标注，不显示任何数值。 */
function Unavailable({ item }: { readonly item: MacroItem }) {
  return (
    <li className="macro__item macro__item--off">
      <div className="macro__title">
        {item.title}
        <span className="ptag ptag--soon">{offTag(item.reason)}</span>
      </div>
      <div className="macro__value tone-na">—</div>
      <div className="macro__sub">{item.reason ?? "暂不可用"}</div>
    </li>
  );
}

function Entry({ item, events }: EntryProps) {
  if (!item.available) return <Unavailable item={item} />;
  return isCalendar(item) ? <Calendar item={item} events={events} /> : <Available item={item} />;
}

const CARD_NOTE =
  "没有接入的条目写明原因，不以抓取网页的方式凑数。日历只有日程，没有预期值与实际值；事件时间为北京时间，条目的「截至」与页面其余时刻按本机时区显示。";

/** 宏观卡：订阅 macro 块。 */
export function MacroCard() {
  return (
    <BlockPanel name="macro" card="macro" title="宏观" note={() => CARD_NOTE}>
      {(block) =>
        block.items.length === 0 ? (
          <p className="tone-na">暂无宏观条目</p>
        ) : (
          <ul className="macro">
            {block.items.map((item) => (
              <Entry key={item.id} item={item} events={block.events} />
            ))}
          </ul>
        )
      }
    </BlockPanel>
  );
}
