import { useCallback, useEffect, useState } from "react";

import { createLogger } from "../../../src/lib/logger.ts";
import { describeError } from "../api/messages.ts";

const log = createLogger("admin.resource");

type Load<T> = () => Promise<T>;

interface Settled<T> {
  readonly load: Load<T>;
  readonly data: T | null;
  readonly error: string | null;
}

export interface Resource<T> {
  /** 最近一次成功的数据；换了查询条件后先清空，不拿旧条件的结果冒充。 */
  readonly data: T | null;
  /** 最近一次请求的错误说明；成功后清掉。有 data 时表示「刷新失败，显示的是旧数据」。 */
  readonly error: string | null;
  readonly reload: () => void;
}

/**
 * 读一个接口。`load` 的引用就是查询条件：换了就重新读，调用方要用模块级函数或 useCallback。
 * `pollMs` 从上一次请求结束起算，慢请求不会叠在一起。
 */
export function useResource<T>(load: Load<T>, pollMs: number | null = null): Resource<T> {
  const [settled, setSettled] = useState<Settled<T> | null>(null);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => {
    setRound((n) => n + 1);
  }, []);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const settle = (next: (previous: Settled<T> | null) => Settled<T>): void => {
      if (!active) return; // 已经换了条件或离开页面，迟到的结果不要
      setSettled(next);
      if (pollMs !== null) timer = setTimeout(reload, pollMs);
    };
    load().then(
      (data) => {
        settle(() => ({ load, data, error: null }));
      },
      (error: unknown) => {
        log.warn("load_failed", { error, round });
        settle((previous) => ({
          load,
          data: previous?.load === load ? previous.data : null,
          error: describeError(error),
        }));
      },
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [load, pollMs, reload, round]);

  const current = settled?.load === load ? settled : null;
  return { data: current?.data ?? null, error: current?.error ?? null, reload };
}
