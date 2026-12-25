import { exchangeName } from "../../components/exchange.ts";
import type { SqueezeRules } from "../../contract/index.ts";
import { fmtDateTime, fmtPrice } from "../../lib/format.ts";
import type { AlertNote } from "../alerts/browserAlerts.ts";
import { stageLabel } from "../squeeze/stageLabel.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";
import type { WatchReject } from "./squeezeAlertSettings.ts";
import type { StageEntry } from "./stageEntries.ts";

/** 妖币提醒的展示文字。全部是纯函数。 */

/** 「只在页面打开时工作」：设提醒的地方要写明。 */
export const PAGE_ONLY_TEXT = "只在本站页面打开时工作";

/** 总开关开着、两个输出开关却都关着：什么都不会发生，必须说出来。 */
export const NO_OUTLET_TEXT = "提示音和浏览器通知都关着，现在不会提醒。至少打开一个。";

export const REJECT_TEXT: Readonly<Record<WatchReject, string>> = {
  invalid: "请填标的代号，例如 ZEPH。",
  duplicate: "这个标的已经在名单里了。",
  full: `最多关注 ${SQUEEZE_ALERTS_CONFIG.watchMax} 个，先删掉几个。`,
};

function noteOf(entry: StageEntry, rules: SqueezeRules, watched: boolean): AlertNote {
  const name = `${entry.sym}（${exchangeName(entry.exchange)}）`;
  const stage = stageLabel(rules, entry.stage);
  const from = entry.prevStage === null ? "" : `，之前是${stageLabel(rules, entry.prevStage)}`;
  return {
    title: watched ? `关注的 ${name} 换到${stage}` : `${name} 进入${stage}`,
    body: `${fmtDateTime(entry.enteredMs)} 开始的一轮扫描发现${from}\n评分 ${entry.score} · 当时 ${fmtPrice(entry.price)}`,
    tag: `squeeze-alert:${entry.id}`,
  };
}

/** 一批变化该弹哪些浏览器通知；太多时后面的合成一条。 */
export function planNotes(
  entries: readonly StageEntry[],
  rules: SqueezeRules,
  watch: readonly string[],
): readonly AlertNote[] {
  const shown = entries
    .slice(0, SQUEEZE_ALERTS_CONFIG.notifyMaxPerBatch)
    .map((entry) => noteOf(entry, rules, watch.includes(entry.sym)));
  const rest = entries.slice(shown.length);
  if (rest.length === 0) return shown;
  const names = [...new Set(rest.map((entry) => entry.sym))].join("、");
  const more = { title: "妖币提醒", body: `另有 ${rest.length} 条：${names}`, tag: `squeeze-alert:more:${rest[0]?.enteredMs ?? 0}` };
  return [...shown, more];
}
