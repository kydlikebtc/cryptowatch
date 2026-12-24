import { describe, expect, it } from "vitest";

import { flushLocks, stubLocks } from "../test/fakeLocks.ts";
import { getRecentLogs } from "./logger.ts";
import { createTabLock } from "./tabLock.ts";

const NAME = "cd.test.lock";

describe("createTabLock · 几个标签页里只让一个去做", () => {
  it("浏览器不支持 Web Locks：各做各的，恒为可做", () => {
    const lock = createTabLock(NAME);
    expect(lock.held()).toBe(true);
    lock.acquire();
    lock.release();
    expect(lock.held()).toBe(true);
  });

  it("没申请之前不算拿到；申请后拿到，放手后又不是", async () => {
    const locks = stubLocks();
    const lock = createTabLock(NAME);
    expect(lock.held()).toBe(false);
    lock.acquire();
    lock.acquire(); // 重复申请不会排两次队
    await flushLocks();
    expect(lock.held()).toBe(true);
    expect(locks.waiting(NAME)).toBe(0);
    lock.release();
    expect(lock.held()).toBe(false);
    await flushLocks();
    expect(locks.isHeld(NAME)).toBe(false);
  });

  it("别的标签页拿着时排队；对方放手后自动接上", async () => {
    const locks = stubLocks();
    const letGo = locks.holdElsewhere(NAME);
    const lock = createTabLock(NAME);
    lock.acquire();
    await flushLocks();
    expect(lock.held()).toBe(false);
    letGo();
    await flushLocks();
    expect(lock.held()).toBe(true);
  });

  it("排队时放手：不再占着队伍，之后可以重新排", async () => {
    const locks = stubLocks();
    const letGo = locks.holdElsewhere(NAME);
    const lock = createTabLock(NAME);
    lock.acquire();
    lock.release();
    expect(locks.waiting(NAME)).toBe(0);
    letGo();
    await flushLocks();
    expect(lock.held()).toBe(false);
    expect(locks.isHeld(NAME)).toBe(false);
    lock.acquire();
    await flushLocks();
    expect(lock.held()).toBe(true);
  });

  it("刚拿到还没轮到回调就放手又重排：只认最后一次申请", async () => {
    const locks = stubLocks();
    const lock = createTabLock(NAME);
    lock.acquire();
    lock.release();
    lock.acquire();
    await flushLocks();
    expect(lock.held()).toBe(true);
    lock.release();
    await flushLocks();
    expect(locks.isHeld(NAME)).toBe(false);
  });

  it("申请本身出错（站点数据被禁用）：退回各做各的并记日志", async () => {
    stubLocks({ broken: true });
    const lock = createTabLock(NAME);
    lock.acquire();
    await flushLocks();
    expect(lock.held()).toBe(true);
    expect(getRecentLogs().some((entry) => entry.event === "lock.failed")).toBe(true);
  });
});
