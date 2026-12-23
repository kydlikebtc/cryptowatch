import type { Exchange } from "../contract/index.ts";

const EXCHANGE_NAME: Readonly<Record<Exchange, string>> = { binance: "币安", okx: "OKX" };
const EXCHANGE_SHORT: Readonly<Record<Exchange, string>> = { binance: "BN", okx: "OK" };

/** 交易所的中文名。 */
export function exchangeName(exchange: Exchange): string {
  return EXCHANGE_NAME[exchange];
}

/** 交易所的两字母缩写，用在紧凑的标签里。 */
export function exchangeShort(exchange: Exchange): string {
  return EXCHANGE_SHORT[exchange];
}
