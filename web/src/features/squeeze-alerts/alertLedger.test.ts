import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getRecentLogs } from "../../lib/logger.ts";
import { stubLocks } from "../../test/fakeLocks.ts";
import { LEDGER_KEY, createAlertLedger } from "./alertLedger.ts";
import type { Delivered, Pending } from "./alertLedger.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";

const { lock, lockTimeoutMs, settleMs, keepMs } = SQUEEZE_ALERTS_CONFIG.ledger;
const DONE: Delivered = { played: true, shown: 1 };

describe("alertLedger · 同一次变化只提醒一次", () => {
  let now = 1_000_000;
  const tab = () => createAlertLedger(window.localStorage, () => now);
  /** 记下每次还差什么没做。 */
  const spy = (result: Delivered) =>
    vi.fn((pending: Pending) => {
      asked.push([[...pending.ring], [...pending.show]]);
      return result;
    });
  let asked: (readonly (readonly string[])[])[] = [];
  const run = async (work: Promise<void>): Promise<void> => {
    await vi.advanceTimersByTimeAsync(lockTimeoutMs * 2);
    await work;
  };

  beforeEach(() => {
    vi.useFakeTimers();
    now = 1_000_000;
    asked = [];
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("两个标签页同时收到：只有先到的那个提醒，后到的什么都不用做", async () => {
    stubLocks();
    const [first, second] = [spy(DONE), spy(DONE)];
    await run(Promise.all([tab().settle(["a"], first), tab().settle(["a"], second)]).then(() => undefined));
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).not.toHaveBeenCalled();
  });

  it("先到的出不了声：通知由它弹，声音留给能响的那个；都做过之后不再重复", async () => {
    stubLocks();
    await run(tab().settle(["a"], spy({ played: false, shown: 1 })));
    await run(tab().settle(["a"], spy({ played: true, shown: 0 })));
    await run(tab().settle(["a", "b"], spy(DONE)));
    expect(asked).toEqual([
      [["a"], ["a"]],
      [["a"], []],
      [["b"], ["b"]],
    ]);
  });

  it("什么都没做成（开关刚被关掉）：不记，之后还能提醒", async () => {
    await run(tab().settle(["a"], spy({ played: false, shown: 0 })));
    expect(window.localStorage.getItem(LEDGER_KEY)).toBeNull();
    await run(tab().settle(["a"], spy(DONE)));
    expect(asked).toHaveLength(2);
  });

  it("没有标签页锁、锁坏了、锁一直被占着：都照样提醒，不漏", async () => {
    await run(tab().settle(["a"], spy(DONE)));
    stubLocks({ broken: true });
    await run(tab().settle(["b"], spy(DONE)));
    const locks = stubLocks();
    const release = locks.holdElsewhere(lock);
    await vi.advanceTimersByTimeAsync(0);
    const waiting = spy(DONE);
    const settled = tab().settle(["c"], waiting);
    await vi.advanceTimersByTimeAsync(lockTimeoutMs - 1);
    expect(waiting).not.toHaveBeenCalled();
    await run(settled);
    expect(waiting).toHaveBeenCalledTimes(1);
    expect(getRecentLogs().filter((entry) => entry.event === "ledger.lock_failed")).toHaveLength(2);
    release();
  });

  it("写完记录后多拿一会儿锁才放手：别的标签页要晚一点才读得到新写的内容", async () => {
    const locks = stubLocks();
    const settled = tab().settle(["a"], spy(DONE));
    await vi.advanceTimersByTimeAsync(settleMs - 1);
    expect(window.localStorage.getItem(LEDGER_KEY)).toContain('"a"');
    expect(locks.isHeld(lock)).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    await settled;
    expect(locks.isHeld(lock)).toBe(false);
  });

  it("过期的、时刻离谱的记录会清掉；存储读不懂时当成没记过", async () => {
    await run(tab().settle(["old"], spy(DONE)));
    now += keepMs + 1;
    await run(tab().settle(["new"], spy(DONE)));
    expect(window.localStorage.getItem(LEDGER_KEY)).not.toContain('"old"');
    now -= 3 * keepMs;
    await run(tab().settle(["back"], spy(DONE)));
    expect(window.localStorage.getItem(LEDGER_KEY)).not.toContain('"new"');
    window.localStorage.setItem(LEDGER_KEY, "{坏了");
    await run(tab().settle(["back"], spy(DONE)));
    expect(asked).toHaveLength(4);
  });

  it("存储不能用：照样提醒", async () => {
    const refuse = () => {
      throw new Error("SecurityError");
    };
    const deliver = spy(DONE);
    await run(createAlertLedger({ getItem: refuse, setItem: refuse }, () => now).settle(["a"], deliver));
    expect(deliver).toHaveBeenCalledTimes(1);
  });

  it("提醒的过程中出错：记日志，不会再做第二遍", async () => {
    stubLocks();
    const deliver = vi.fn(() => {
      throw new Error("boom");
    });
    await run(tab().settle(["a"], deliver));
    expect(deliver).toHaveBeenCalledTimes(1);
    expect(getRecentLogs().some((entry) => entry.event === "ledger.deliver_failed")).toBe(true);
  });
});
