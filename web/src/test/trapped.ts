/** 读到 key 就抛错的数据：模拟「过了校验、但某张卡算不出来」。 */
export function trapped<T extends object>(value: T, key: keyof T): T {
  return new Proxy(value, {
    get: (target, prop, receiver): unknown => {
      if (prop === key) throw new Error(`读不了 ${String(key)}`);
      return Reflect.get(target, prop, receiver);
    },
  });
}
