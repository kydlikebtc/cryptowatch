import { createContext, use, useEffect, useState, useSyncExternalStore } from "react";

import type { BlockName } from "../contract/index.ts";
import { createStore } from "../lib/store.ts";
import type { Store } from "../lib/store.ts";

/**
 * 不在当前页面上、却要一直同步的块：由用它的功能自己登记（例如妖币提醒开着时的 squeeze 块），
 * 同步范围（见 pageScope.ts）据此扩大。登记处在会话层，功能在它里面，所以用一个小容器往上传。
 */
export type ExtraBlocks = Store<ReadonlyMap<string, readonly BlockName[]>>;

const NONE: ReadonlyMap<string, readonly BlockName[]> = new Map();

export const ExtraBlocksContext = createContext<ExtraBlocks>(createStore(NONE));

export function useExtraBlocksStore(): ExtraBlocks {
  const [store] = useState<ExtraBlocks>(() => createStore(NONE));
  return store;
}

/** 现在登记着的全部块；没人登记时引用不变。 */
export function useExtraBlocks(store: ExtraBlocks): ReadonlyMap<string, readonly BlockName[]> {
  return useSyncExternalStore(store.subscribe, store.getState);
}

/** 登记：active 期间一直同步这些块，变回 false 或组件卸载时撤销。`names` 请写成模块常量。 */
export function useKeepBlocks(owner: string, names: readonly BlockName[], active: boolean): void {
  const store = use(ExtraBlocksContext);
  useEffect(() => {
    if (!active) return undefined;
    store.setState((current) => new Map([...current, [owner, names]]));
    return () => {
      store.setState((current) => new Map([...current].filter(([name]) => name !== owner)));
    };
  }, [active, names, owner, store]);
}
