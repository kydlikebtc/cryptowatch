import { Pct } from "../../components/Num.tsx";
import type { MacroItem } from "../../contract/index.ts";
import { fmtDateTime } from "../../lib/format.ts";
import { fmtMacroValue } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";

function Available({ item }: { readonly item: MacroItem }) {
  return (
    <li className="macro__item">
      <div className="macro__title">{item.title}</div>
      <div className="macro__value num">{fmtMacroValue(item.value, item.unit)}</div>
      <div className="macro__sub">
        <span>
          7 日 <Pct value={item.change_7d_pct} />
        </span>
        {item.as_of_ms === null ? null : <span className="num">截至 {fmtDateTime(item.as_of_ms)}</span>}
        {item.source === null ? null : <span>来源 {item.source}</span>}
      </div>
    </li>
  );
}

/** 未接入 / 拉取失败的条目：明确标注，不显示任何数值。 */
function Unavailable({ item }: { readonly item: MacroItem }) {
  // 原因里写明「未接入」的是本期不做的条目；其余是已接入但这一轮没拿到数据。
  const tag = item.reason?.includes("未接入") === false ? "暂不可用" : "未接入";
  return (
    <li className="macro__item macro__item--off">
      <div className="macro__title">
        {item.title}
        <span className="ptag ptag--soon">{tag}</span>
      </div>
      <div className="macro__value tone-na">—</div>
      <div className="macro__sub">{item.reason ?? "暂不可用"}</div>
    </li>
  );
}

/** 宏观卡：订阅 macro 块。 */
export function MacroCard() {
  return (
    <BlockPanel
      name="macro"
      title="宏观"
      note={() => "没有已核实免费数据源的条目本期不接入，不以抓取网页的方式凑数。"}
    >
      {(block) =>
        block.items.length === 0 ? (
          <p className="tone-na">暂无宏观条目</p>
        ) : (
          <ul className="macro">
            {block.items.map((item) =>
              item.available ? <Available key={item.id} item={item} /> : <Unavailable key={item.id} item={item} />,
            )}
          </ul>
        )
      }
    </BlockPanel>
  );
}
