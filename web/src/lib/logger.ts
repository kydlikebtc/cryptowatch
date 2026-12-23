/**
 * 结构化日志。业务代码只用这里的 logger，不直接碰 console。
 * 每条日志 = { ts, level, logger, event, ctx }，最近 200 条留在内存里，
 * 排查线上问题时可在控制台执行 `__cdLogs()` 导出。
 */

export type LogLevel = "debug" | "info" | "warn" | "error";

export interface LogEntry {
  readonly ts: string;
  readonly level: LogLevel;
  readonly logger: string;
  readonly event: string;
  readonly ctx: Readonly<Record<string, unknown>>;
}

export type LogSink = (entry: LogEntry) => void;

export interface Logger {
  debug(event: string, ctx?: Record<string, unknown>): void;
  info(event: string, ctx?: Record<string, unknown>): void;
  warn(event: string, ctx?: Record<string, unknown>): void;
  error(event: string, ctx?: Record<string, unknown>): void;
}

const LEVEL_ORDER: Readonly<Record<LogLevel, number>> = { debug: 10, info: 20, warn: 30, error: 40 };
const RING_SIZE = 200;

function isLogLevel(value: unknown): value is LogLevel {
  return typeof value === "string" && value in LEVEL_ORDER;
}

function defaultLevel(): LogLevel {
  const configured: unknown = import.meta.env.VITE_LOG_LEVEL;
  if (isLogLevel(configured)) return configured;
  return import.meta.env.DEV ? "debug" : "warn";
}

/* eslint-disable no-console -- 全仓唯一允许写控制台的地方 */
const consoleSink: LogSink = (entry) => {
  const line = JSON.stringify(entry);
  if (entry.level === "error") console.error(line);
  else if (entry.level === "warn") console.warn(line);
  else if (entry.level === "info") console.info(line);
  else console.debug(line);
};
/* eslint-enable no-console */

let currentLevel: LogLevel = defaultLevel();
let currentSink: LogSink = consoleSink;
let ring: readonly LogEntry[] = [];

export function setLogLevel(level: LogLevel): void {
  currentLevel = level;
}

export function setLogSink(sink: LogSink): void {
  currentSink = sink;
}

/** 恢复默认级别、默认 sink 并清空缓冲（测试用）。 */
export function resetLogger(): void {
  currentLevel = defaultLevel();
  currentSink = consoleSink;
  ring = [];
}

export function getRecentLogs(): readonly LogEntry[] {
  return ring;
}

function normalize(ctx: Record<string, unknown> | undefined): Readonly<Record<string, unknown>> {
  if (!ctx) return {};
  return Object.fromEntries(
    Object.entries(ctx).map(([key, value]) => [key, value instanceof Error ? String(value) : value]),
  );
}

function emit(level: LogLevel, logger: string, event: string, ctx?: Record<string, unknown>): void {
  if (LEVEL_ORDER[level] < LEVEL_ORDER[currentLevel]) return;
  const entry: LogEntry = {
    ts: new Date().toISOString(),
    level,
    logger,
    event,
    ctx: normalize(ctx),
  };
  ring = [...ring.slice(-(RING_SIZE - 1)), entry];
  try {
    currentSink(entry);
  } catch {
    // 日志通道出问题不能拖垮业务。
  }
}

export function createLogger(name: string): Logger {
  return {
    debug: (event, ctx) => {
      emit("debug", name, event, ctx);
    },
    info: (event, ctx) => {
      emit("info", name, event, ctx);
    },
    warn: (event, ctx) => {
      emit("warn", name, event, ctx);
    },
    error: (event, ctx) => {
      emit("error", name, event, ctx);
    },
  };
}
