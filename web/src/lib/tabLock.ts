import { createLogger } from "./logger.ts";

/**
 * 几个标签页里只让一个去做某件事（例如同一声提示只响一次）。
 * 用浏览器的 Web Locks：拿着锁的标签页关掉、崩溃或放手后，浏览器自动把锁交给下一个排队的，
 * 不需要自己写心跳。不支持 Web Locks（老浏览器、非安全上下文）时退回「各做各的」。
 */

const log = createLogger("lib.tabLock");

export interface TabLock {
  /** 开始排队；已经在排或已经拿到时什么也不做。 */
  readonly acquire: () => void;
  /** 放手或退出排队。 */
  readonly release: () => void;
  /** 这件事现在是不是该由本标签页来做。浏览器不支持锁时恒为 true。 */
  readonly held: () => boolean;
}

/** 一次申请：排队用的取消信号，以及拿到之后怎么放手。 */
interface Claim {
  readonly controller: AbortController;
  readonly done: Promise<void>;
  readonly letGo: () => void;
}

function newClaim(): Claim {
  let letGo: () => void = () => undefined;
  const done = new Promise<void>((resolve) => {
    letGo = resolve;
  });
  return { controller: new AbortController(), done, letGo };
}

function lockManager(): LockManager | null {
  return "locks" in navigator ? navigator.locks : null;
}

export function createTabLock(name: string): TabLock {
  let claim: Claim | null = null;
  let holding = false;
  let broken = false;
  const wait = async (locks: LockManager, mine: Claim): Promise<void> => {
    try {
      await locks.request(name, { signal: mine.controller.signal }, () => {
        // 轮到时可能已经放手（甚至又重新排了一次）：只认最后一次申请。
        if (claim !== mine) return undefined;
        holding = true;
        log.info("lock.held", { name });
        return mine.done;
      });
    } catch (error) {
      if (mine.controller.signal.aborted) return;
      broken = true;
      log.warn("lock.failed", { name, error });
    }
  };
  return {
    acquire: () => {
      const locks = lockManager();
      if (locks === null || broken || claim !== null) return;
      claim = newClaim();
      void wait(locks, claim);
    },
    release: () => {
      if (claim === null) return;
      const mine = claim;
      claim = null;
      if (holding) log.info("lock.released", { name });
      holding = false;
      mine.controller.abort();
      mine.letGo();
    },
    held: () => holding || broken || lockManager() === null,
  };
}
