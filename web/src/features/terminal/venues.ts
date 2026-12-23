/** 场所代号 → 中文名。契约里的场所是固定枚举，新增场所时这里要跟着加。 */
const VENUE_NAMES: Readonly<Record<string, string>> = {
  total: "全所合计",
  binance: "币安",
  binance_usdm: "币安 U 本位",
  binance_coinm: "币安币本位",
  bybit: "Bybit",
  okx: "OKX",
  coinbase: "Coinbase",
  hyperliquid: "Hyperliquid",
  deribit: "Deribit",
};

export function venueName(venue: string): string {
  return VENUE_NAMES[venue] ?? venue;
}
