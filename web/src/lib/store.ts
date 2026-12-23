/** 极简的不可变状态容器，配合 React 的 useSyncExternalStore 使用。 */
export interface Store<T> {
  readonly getState: () => T;
  readonly setState: (updater: (state: T) => T) => void;
  readonly subscribe: (listener: () => void) => () => void;
}

export function createStore<T>(initial: T): Store<T> {
  let state = initial;
  let listeners: readonly (() => void)[] = [];
  return {
    getState: () => state,
    setState: (updater) => {
      const next = updater(state);
      if (Object.is(next, state)) return;
      state = next;
      for (const listener of listeners) listener();
    },
    subscribe: (listener) => {
      listeners = [...listeners, listener];
      return () => {
        listeners = listeners.filter((l) => l !== listener);
      };
    },
  };
}
