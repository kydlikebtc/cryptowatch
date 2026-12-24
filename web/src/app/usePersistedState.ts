import { useCallback, useRef, useState } from "react";
import type { z } from "zod";

import { createLogger } from "../lib/logger.ts";
import type { PrefsStorage } from "../lib/prefs.ts";
import { useServices } from "./servicesContext.ts";

const log = createLogger("app.persisted");

type Change<T> = T | ((current: T) => T);

/** 读不到、读不懂一律退回默认值：筛选这类状态丢了只是要重新点一次，不能让页面打不开。 */
function load<T>(storage: PrefsStorage, key: string, schema: z.ZodType<T>, fallback: T): T {
  try {
    const raw = storage.getItem(key);
    if (raw === null) return fallback;
    const parsed = schema.safeParse(parseJson(raw));
    if (parsed.success) return parsed.data;
    log.warn("persisted.invalid", { key, raw });
  } catch (error) {
    log.warn("persisted.load_failed", { key, error });
  }
  return fallback;
}

function parseJson(raw: string): unknown {
  try {
    return JSON.parse(raw);
  } catch {
    return undefined;
  }
}

function save(storage: PrefsStorage, key: string, value: unknown): void {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch (error) {
    log.warn("persisted.save_failed", { key, error });
  }
}

/**
 * 存在 localStorage 里的组件状态（筛选、排序、开关），写法同 useState。
 * `schema` 与 `fallback` 请写成模块常量；键名带版本号，结构变了就换键。
 */
export function usePersistedState<T>(
  key: string,
  schema: z.ZodType<T>,
  fallback: T,
): readonly [T, (change: Change<T>) => void] {
  const { storage } = useServices();
  const [value, setValue] = useState<T>(() => load(storage, key, schema, fallback));
  // 以它为准算下一个值：同一次事件里连改两次也不会互相覆盖。
  const latest = useRef(value);
  const update = useCallback(
    (change: Change<T>) => {
      const next = typeof change === "function" ? (change as (current: T) => T)(latest.current) : change;
      latest.current = next;
      setValue(next);
      save(storage, key, next);
    },
    [storage, key],
  );
  return [value, update];
}
