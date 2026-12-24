import { PAGES } from "../../app/pageScope.ts";
import type { HealthFactors } from "../../config.ts";
import { TERMINAL_BLOCK_NAMES } from "../../contract/index.ts";
import type { BlockName, DataHealth, TerminalBlockName } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockState, BlocksState } from "../../data/blockStore.ts";
import { fmtAge } from "../../lib/format.ts";
import { TERMINAL_BLOCK_LABEL } from "../terminal/blockMeta.ts";
import { ageLevel, describeSource, sortAlerts } from "./health.ts";
import type { AgeLevel, HealthAlert } from "./health.ts";

/**
 * 终端页的顶部告警：只看终端页订阅的块。每张卡片自己会标延迟 / 过期，
 * 这里把它们按种类各汇总成一条，让人不用滚动整页就知道哪几块有问题。
 */

export interface TerminalHealthInput {
  readonly states: BlocksState;
  readonly nowMs: number;
  /** 正在历史回放：哪些块当时没有快照由回放横幅说明，这里不重复。 */
  readonly replaying?: boolean;
}

export interface Entry {
  readonly label: string;
  readonly state: BlockState<BlockName>;
}

const PAGE = PAGES.terminal.label;
const SEP = "、";

export function entryOf(name: TerminalBlockName, state: BlockState<BlockName>): Entry {
  return { label: TERMINAL_BLOCK_LABEL[name], state };
}

function entriesOf(states: BlocksState): readonly Entry[] {
  return TERMINAL_BLOCK_NAMES.map((name) => entryOf(name, states[name]));
}

/** 刚回到页面、旧数据还在对账（loading）的块先不判断年龄。 */
export function levelOf(entry: Entry, nowMs: number, factors: HealthFactors): AgeLevel | null {
  const { envelope, status } = entry.state;
  const confirmedMs = confirmedMsOf(entry.state);
  if (envelope === null || confirmedMs === null || status === "loading") return null;
  return ageLevel(confirmedMs, envelope.cadence_s, nowMs, factors);
}

export function agedList(entries: readonly Entry[], nowMs: number): string {
  return entries
    .map((entry) => `${entry.label}（${fmtAge(nowMs - (confirmedMsOf(entry.state) ?? nowMs))}）`)
    .join(SEP);
}

function ageAlerts(entries: readonly Entry[], nowMs: number, factors: HealthFactors): readonly HealthAlert[] {
  const stale = entries.filter((entry) => levelOf(entry, nowMs, factors) === "stale");
  const delayed = entries.filter((entry) => levelOf(entry, nowMs, factors) === "delayed");
  const alerts: HealthAlert[] = [];
  if (stale.length > 0) {
    alerts.push({
      id: "terminal:stale",
      kind: "age",
      level: "danger",
      title: `${PAGE} · 数据过期`,
      detail: `${agedList(stale, nowMs)}已超过正常更新间隔的 ${factors.staleFactor} 倍没有更新，对应卡片的数值可能已失真，请勿据此判断。`,
    });
  }
  if (delayed.length > 0) {
    alerts.push({
      id: "terminal:delayed",
      kind: "age",
      level: "warn",
      title: `${PAGE} · 数据延迟`,
      detail: `${agedList(delayed, nowMs)}更新慢于正常节奏。`,
    });
  }
  return alerts;
}

/** 读取失败的块按原因合并：同一个原因只说一遍。没有失败的为空串。 */
export function reasonList(entries: readonly Entry[]): string {
  const byReason = new Map<string, string[]>();
  for (const entry of entries) {
    if (entry.state.error === null) continue;
    byReason.set(entry.state.error, [...(byReason.get(entry.state.error) ?? []), entry.label]);
  }
  return [...byReason].map(([reason, labels]) => `${labels.join(SEP)}：${reason}`).join("；");
}

function refreshAlerts(entries: readonly Entry[]): readonly HealthAlert[] {
  const detail = reasonList(entries);
  if (detail === "") return [];
  return [{ id: "terminal:refresh", kind: "refresh", level: "warn", title: `${PAGE} · 读取失败`, detail }];
}

/** 部分块还没有数据时说明是哪些；全部都没有时各卡片自己会显示「暂无数据」，不重复。 */
function missingAlerts(entries: readonly Entry[]): readonly HealthAlert[] {
  const missing = entries.filter((entry) => entry.state.status === "no_data");
  const hasAny = entries.some((entry) => entry.state.envelope !== null);
  if (missing.length === 0 || !hasAny) return [];
  return [
    {
      id: "terminal:missing",
      kind: "missing",
      level: "info",
      title: `${PAGE} · 部分数据暂缺`,
      detail: `${missing.map((entry) => entry.label).join(SEP)}还没有数据：计算节点尚未推送，对应卡片暂时为空。`,
    },
  ];
}

/** 带数据源健康的信封（market 与 hl_positions）。 */
interface HealthEnvelope {
  readonly generated_ms: number;
  readonly payload: { readonly data_health: readonly DataHealth[] };
}

/**
 * 一个服务自己上报的数据源健康，合成一条。「上次成功 X 前」从信封的生成时刻往回算，不用页面时钟：
 * 那之后有没有成功过，这份快照并不知道；回放抽稀过的快照会把几秒前的失败说成几十分钟前。
 */
function sourceAlert(id: string, name: string, envelope: HealthEnvelope | null): readonly HealthAlert[] {
  if (envelope === null) return [];
  const sources = envelope.payload.data_health;
  const failing = sources.filter((source) => !source.ok);
  if (failing.length === 0) return [];
  return [
    {
      id,
      kind: "source",
      level: "warn",
      title: `${name}数据源异常（${failing.length}/${sources.length}）`,
      detail: failing.map((source) => describeSource(source, envelope.generated_ms)).join("；"),
    },
  ];
}

/** 行情服务在 market 块里上报，链上服务在 hl_positions 块里上报。 */
function sourceAlerts(states: BlocksState): readonly HealthAlert[] {
  return [
    ...sourceAlert("terminal:source", "行情", states.market.envelope),
    ...sourceAlert("terminal:source:chain", "链上", states.hl_positions.envelope),
  ];
}

/** 汇总终端页顶部告警条的内容，最严重的排最前。 */
export function buildTerminalAlerts(input: TerminalHealthInput, factors: HealthFactors): readonly HealthAlert[] {
  const entries = entriesOf(input.states);
  return sortAlerts([
    ...ageAlerts(entries, input.nowMs, factors),
    ...refreshAlerts(entries),
    ...sourceAlerts(input.states),
    ...(input.replaying === true ? [] : missingAlerts(entries)),
  ]);
}
