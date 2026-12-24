/** 只能看、不能改的一面：交给只需要订阅的使用者。 */
export interface ReadableStore<T> {
  readonly getState: () => T;
  readonly subscribe: (listener: () => void) => () => void;
}

/** 极简的不可变状态容器，配合 React 的 useSyncExternalStore 使用。 */
export interface Store<T> extends ReadableStore<T> {
  readonly setState: (updater: (state: T) => T) => void;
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
