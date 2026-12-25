import { z } from "zod";

import { createLogger } from "../../lib/logger.ts";
import type { PrefsStorage } from "../../lib/prefs.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";

/**
 * 几个标签页共用的「这条提醒过没有」记录：同一次换阶段只响一声、只弹一条。
 * 声音本来就只有拿着标签页锁的那个会响，但它响过之后关掉，接手的标签页可能才刚收到同一份数据；
 * 通知靠相同的 tag 互相顶掉，但前一条已经被用户划掉时又会弹出来。所以两样都要记下来。
 */

const log = createLogger("squeezeAlerts.ledger");
const { lock: LOCK, lockTimeoutMs, settleMs, keepMs, max } = SQUEEZE_ALERTS_CONFIG.ledger;

export const LEDGER_KEY = "cd.squeeze_alerts.done.v1";

const RecordSchema = z.object({ id: z.string(), ms: z.number(), rung: z.boolean(), shown: z.boolean() });
type LedgerRecord = z.infer<typeof RecordSchema>;

/** 还没响过的、还没弹过的。 */
export interface Pending {
  readonly ring: ReadonlySet<string>;
  readonly show: ReadonlySet<string>;
}

/** 这一次真的做成了什么。 */
export interface Delivered {
  readonly played: boolean;
  readonly shown: number;
}

export interface AlertLedger {
  /**
   * 对一批变化做一次「查记录 → 提醒 → 记下来」，整个过程同一时刻只有一个标签页在做。
   * deliver 可能不被调用（全都提醒过了）。
   */
  readonly settle: (ids: readonly string[], deliver: (pending: Pending) => Delivered) => Promise<void>;
}

/** 拿着锁做一件事（work 自己兜住异常）；没有这个接口、拿不到、等太久，都直接做。 */
async function withLock(work: () => Promise<void>): Promise<void> {
  if (!("locks" in navigator)) {
    await work();
    return;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => {
    controller.abort();
  }, lockTimeoutMs);
  try {
    await navigator.locks.request(LOCK, { signal: controller.signal }, async () => {
      clearTimeout(timer);
      await work();
    });
  } catch (error) {
    log.warn("ledger.lock_failed", { error });
    await work();
  } finally {
    clearTimeout(timer);
  }
}

export function createAlertLedger(storage: PrefsStorage, nowMs: () => number): AlertLedger {
  const read = (): readonly LedgerRecord[] => {
    try {
      const parsed = z.array(RecordSchema).safeParse(JSON.parse(storage.getItem(LEDGER_KEY) ?? "[]"));
      return parsed.success ? parsed.data : [];
    } catch (error) {
      log.warn("ledger.load_failed", { error });
      return [];
    }
  };
  const write = (records: readonly LedgerRecord[]): void => {
    try {
      storage.setItem(LEDGER_KEY, JSON.stringify(records));
    } catch (error) {
      log.warn("ledger.save_failed", { error });
    }
  };
  /** 返回有没有写下新的记录。 */
  const settleOnce = (ids: readonly string[], deliver: (pending: Pending) => Delivered): boolean => {
    const now = nowMs();
    // 时钟可能被改过：时刻在很久以后的记录同样丢掉，否则永远清不掉。
    const kept = read().filter((record) => Math.abs(now - record.ms) <= keepMs);
    const past = new Map(kept.map((record) => [record.id, record]));
    const ring = new Set(ids.filter((id) => past.get(id)?.rung !== true));
    const show = new Set(ids.filter((id) => past.get(id)?.shown !== true));
    if (ring.size === 0 && show.size === 0) {
      log.info("ledger.already_done", { count: ids.length });
      return false;
    }
    const { played, shown } = deliver({ ring, show });
    if (!played && shown === 0) return false;
    const updated = ids.map((id): LedgerRecord => {
      const before = past.get(id);
      return { id, ms: now, rung: played || before?.rung === true, shown: shown > 0 || before?.shown === true };
    });
    write([...kept.filter((record) => !ids.includes(record.id)), ...updated].slice(-max));
    return true;
  };
  return {
    settle: (ids, deliver) =>
      withLock(async () => {
        try {
          if (!settleOnce(ids, deliver)) return;
        } catch (error) {
          log.error("ledger.deliver_failed", { error, count: ids.length });
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, settleMs));
      }),
  };
}
