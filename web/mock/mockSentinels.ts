/**
 * 开发用假哨兵：`pnpm dev:mock` 时每隔一段时间往 sentinels 块里加一条新事件，
 * 用来在本机看「新事件高亮 / 提示音 / 浏览器通知」。事件内容是写死的样例文案，不对应任何真实行情。
 *
 * 不起后台定时器：第 k 条事件的时刻固定为 startMs + k × intervalMs，任何时候都能由「现在」直接算出该有几条。
 */
import { createHash } from "node:crypto";

/** 块里最多带多少条事件（与契约的 MAX_BLOCK_EVENTS 一致）。 */
const MAX_EVENTS = 40;
/** 重要事件最多列多少条（与契约的 MAX_IMPORTANT_EVENTS 一致）。 */
const MAX_IMPORTANT = 60;
const DAY_MS = 86_400_000;
const ID_HEX_CHARS = 16;

interface Template {
  readonly cat: string;
  readonly rule_id: string;
  readonly dir: 1 | -1 | 0;
  readonly severity: "info" | "warn" | "alert";
  readonly price: number | null;
  readonly title: string;
  readonly lines: readonly string[];
  readonly context: string | null;
  readonly kv: readonly (readonly [string, string])[];
}

const CONTEXT = "4H 箱体内，现价在价值区内";

/** 轮流出现的样例事件：覆盖各类别、三种严重度、三种方向，以及「没有上下文行」的情况。 */
const TEMPLATES: readonly Template[] = [
  {
    cat: "market",
    rule_id: "price_spike",
    dir: 1,
    severity: "warn",
    price: 97_560,
    title: "15 分钟急涨 0.74%（模拟）",
    lines: ["涨幅相当于 1.9 倍 1H ATR", "量能为 7 日同窗口均量的 2.6 倍"],
    context: CONTEXT,
    kv: [
      ["涨跌幅", "+0.74%"],
      ["ATR 倍数", "1.9"],
    ],
  },
  {
    cat: "derivatives",
    rule_id: "spot_cvd_extreme",
    dir: -1,
    severity: "info",
    price: 97_380,
    title: "4H 现货净卖出偏离常态（模拟）",
    lines: ["现货净量的 30 日同窗口 z 值为 −2.7", "同期永续 z 值 −0.4：抛压主要来自现货"],
    context: CONTEXT,
    kv: [
      ["现货 z", "-2.7"],
      ["永续 z", "-0.4"],
    ],
  },
  {
    cat: "market",
    rule_id: "liq_burst",
    dir: -1,
    severity: "alert",
    price: 96_940,
    title: "多头强平放量（模拟）",
    lines: ["近 5 分钟强平额 $21.3M，为 7 日同窗口均值的 5.2 倍", "多头 $19.8M · 空头 $1.5M"],
    context: "4H 箱体内，现价在价值区下方",
    kv: [
      ["强平额", "$21.3M"],
      ["倍数", "5.2"],
    ],
  },
  {
    cat: "structure",
    rule_id: "target_hit",
    dir: 1,
    severity: "warn",
    price: 97_530,
    title: "1H 向上破位到达 TP1（模拟）",
    lines: ["最高 97,540 触及 TP1 97,525", "破位后 6 小时，已延伸 0.80 倍箱宽"],
    context: "4H 向上破位后第 7 小时，温和放量，已到 TP1",
    kv: [
      ["周期", "1H"],
      ["TP1", "97,525"],
    ],
  },
  {
    cat: "options",
    rule_id: "maxpain_shift",
    dir: 0,
    severity: "warn",
    price: 97_300,
    title: "12-25 交割日痛点上移（模拟）",
    lines: ["痛点由 95,000 移到 98,000，变动 3.2%"],
    context: CONTEXT,
    kv: [
      ["交割日", "2026-12-25"],
      ["痛点", "98,000"],
    ],
  },
  {
    cat: "system",
    rule_id: "data_health",
    dir: 0,
    severity: "info",
    price: null,
    title: "数据源异常：okx.ws（模拟）",
    lines: ["已连续 5 分钟以上取不到数据"],
    context: null,
    kv: [["数据源", "okx.ws"]],
  },
];

interface CatCount {
  readonly cat: string;
  readonly name: string;
  readonly n: number;
}

export interface SentinelsPayload {
  readonly events: readonly Readonly<Record<string, unknown>>[];
  readonly counts_24h: readonly CatCount[];
  readonly rule_version: string;
  /** 近 24 小时 warn 以上的事件；null 的总数表示旧快照不知道。 */
  readonly important: readonly Readonly<Record<string, unknown>>[];
  readonly important_n_24h: number | null;
}

export interface SentinelFeedOptions {
  /** 从什么时候开始计（开发服务器启动时刻）。 */
  readonly startMs: number;
  /** 两条模拟事件的间隔；≤ 0 表示不产生。 */
  readonly intervalMs: number;
}

export interface SentinelFeed {
  /** 到 nowMs 为止该有几条模拟事件。 */
  readonly count: (nowMs: number) => number;
  /** 把模拟事件并进夹具的 payload（最新在前，总数不超过 40，类别计数与重要事件同步增加）。 */
  readonly merge: (payload: SentinelsPayload, nowMs: number) => SentinelsPayload;
  /** 内容哈希跟着事件条数变：页面靠它知道块换了内容。 */
  readonly hash: (baseHash: string, nowMs: number) => string;
}

function sha256Hex(text: string): string {
  return createHash("sha256").update(text).digest("hex");
}

function templateOf(index: number): Template {
  const template = TEMPLATES[(index - 1) % TEMPLATES.length];
  if (!template) throw new Error("没有可用的模拟事件模板");
  return template;
}

function buildEvent(index: number, tsMs: number, ruleVersion: string): Readonly<Record<string, unknown>> {
  const template = templateOf(index);
  const dedupKey = `${template.rule_id}:mock:${index}`;
  return {
    ...template,
    // 与真实事件同一套算法：sha256("{dedup_key}|{ts_ms}") 的前 16 个十六进制字符。
    id: sha256Hex(`${dedupKey}|${tsMs}`).slice(0, ID_HEX_CHARS),
    ts_ms: tsMs,
    rule_version: ruleVersion,
    dedup_key: dedupKey,
  };
}

export function createSentinelFeed({ startMs, intervalMs }: SentinelFeedOptions): SentinelFeed {
  const count = (nowMs: number): number =>
    intervalMs <= 0 ? 0 : Math.max(0, Math.floor((nowMs - startMs) / intervalMs));
  return {
    count,
    merge: (payload, nowMs) => {
      const total = count(nowMs);
      const build = (index: number): Readonly<Record<string, unknown>> =>
        buildEvent(index, startMs + index * intervalMs, payload.rule_version);
      // 近 24 小时的模拟事件序号，最新在前；只有真正进块的那几十条才去算内容与 id。
      const inDay = total === 0 ? 0 : Math.min(total, Math.floor(DAY_MS / intervalMs));
      const recent = Array.from({ length: inDay }, (_, offset) => total - offset);
      const important = recent.filter((index) => templateOf(index).severity !== "info");
      const added = (cat: string): number => recent.filter((index) => templateOf(index).cat === cat).length;
      return {
        ...payload,
        events: [...recent.slice(0, MAX_EVENTS).map(build), ...payload.events].slice(0, MAX_EVENTS),
        counts_24h: payload.counts_24h.map((entry) => ({ ...entry, n: entry.n + added(entry.cat) })),
        important: [...important.slice(0, MAX_IMPORTANT).map(build), ...payload.important].slice(0, MAX_IMPORTANT),
        important_n_24h: payload.important_n_24h === null ? null : payload.important_n_24h + important.length,
      };
    },
    hash: (baseHash, nowMs) => {
      const total = count(nowMs);
      return total === 0 ? baseHash : sha256Hex(`${baseHash}|${total}`);
    },
  };
}
