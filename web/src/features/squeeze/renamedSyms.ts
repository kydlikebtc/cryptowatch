/**
 * 改过名的合约：合约里的代号 → 数据里用的代号（现货与另一所也用它）。
 *
 * 与妖币服务的 `squeeze/renames.py` 同一张表，改一处要改两处；服务那边有测试比对。
 * 网页也要认：以前关注的 RAYSOL 不换成 RAY 就再也对不上数据，也没有任何提示。
 */
export const RENAMED_SYMS: ReadonlyMap<string, string> = new Map([
  ["RAYSOL", "RAY"],
  ["LUNA2", "LUNA"],
  ["DODOX", "DODO"],
]);

/** 换成数据里用的代号；表里没有的原样返回。 */
export function currentSym(sym: string): string {
  return RENAMED_SYMS.get(sym) ?? sym;
}
