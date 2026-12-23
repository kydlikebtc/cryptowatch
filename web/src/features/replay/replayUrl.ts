/** 回放时刻在地址里的参数名：`?at=<UTC 毫秒>`。 */
const PARAM = "at";

/** 读出回放时刻；没有或不是正整数毫秒为 null（按实时处理）。 */
export function parseAt(params: URLSearchParams): number | null {
  const raw = params.get(PARAM);
  if (raw === null || !/^\d+$/.test(raw)) return null;
  const atMs = Number(raw);
  return Number.isSafeInteger(atMs) && atMs > 0 ? atMs : null;
}

/** 换上（或去掉）回放时刻，其余参数原样保留；返回新对象。 */
export function withAt(params: URLSearchParams, atMs: number | null): URLSearchParams {
  const next = new URLSearchParams(params);
  if (atMs === null) next.delete(PARAM);
  else next.set(PARAM, String(atMs));
  return next;
}
