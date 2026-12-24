import { onTestFinished } from "vitest";

/**
 * 假的 Web Locks（jsdom 没有）：只实现独占锁的排队、放手与取消排队，够测「几个标签页里只有一个出声」。
 * 同一个用例里的所有使用者共用它，就像同一个浏览器里的几个标签页。用例结束自动卸掉。
 */
export interface FakeLocks {
  /** 某把锁现在有没有人拿着。 */
  readonly isHeld: (name: string) => boolean;
  /** 还在排队的个数（不含拿着的那个）。 */
  readonly waiting: (name: string) => number;
  /** 另一个标签页把锁拿走；返回放手函数。 */
  readonly holdElsewhere: (name: string) => () => void;
}

interface Waiter {
  readonly run: () => Promise<unknown>;
}

export interface FakeLocksOptions {
  /** 申请一律失败（例如浏览器禁用了站点数据）。 */
  readonly broken?: boolean;
}

export function stubLocks(options: FakeLocksOptions = {}): FakeLocks {
  const queues = new Map<string, readonly Waiter[]>();
  const queueOf = (name: string): readonly Waiter[] => queues.get(name) ?? [];
  const leave = (name: string, waiter: Waiter): void => {
    const wasFirst = queueOf(name)[0] === waiter;
    queues.set(
      name,
      queueOf(name).filter((other) => other !== waiter),
    );
    if (wasFirst) void queueOf(name)[0]?.run();
  };
  const request = (name: string, config: LockOptions, grant: () => unknown): Promise<unknown> => {
    if (options.broken === true) return Promise.reject(new DOMException("denied", "SecurityError"));
    return new Promise((resolve, reject) => {
      let granted = false;
      const waiter: Waiter = {
        run: async () => {
          granted = true;
          await Promise.resolve(); // 真实浏览器里锁总是异步给的
          resolve(await grant());
          leave(name, waiter);
        },
      };
      queues.set(name, [...queueOf(name), waiter]);
      config.signal?.addEventListener("abort", () => {
        if (granted) return;
        leave(name, waiter);
        reject(new DOMException("aborted", "AbortError"));
      });
      if (queueOf(name)[0] === waiter) void waiter.run();
    });
  };
  Object.defineProperty(navigator, "locks", { configurable: true, value: { request } });
  onTestFinished(() => {
    Reflect.deleteProperty(navigator, "locks");
  });
  return {
    isHeld: (name) => queueOf(name).length > 0,
    waiting: (name) => Math.max(0, queueOf(name).length - 1),
    holdElsewhere: (name) => {
      let letGo: () => void = () => undefined;
      const held = new Promise<void>((resolve) => {
        letGo = resolve;
      });
      void request(name, {}, () => held);
      return () => {
        letGo();
      };
    },
  };
}

/** 等排队、放手这些微任务跑完。 */
export async function flushLocks(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}
