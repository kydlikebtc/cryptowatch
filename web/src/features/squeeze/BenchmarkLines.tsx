import type { BenchmarkText } from "./benchmark.ts";

/** 跟在收益下面的小字：比同期 BTC、比同所多还是少。 */
export function BenchmarkLines({ text }: { readonly text: BenchmarkText }) {
  return text.lines.map((line) => (
    <span key={line} className="outcome__range num" title={text.title}>
      {line}
    </span>
  ));
}
