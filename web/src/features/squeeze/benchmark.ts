import type { Outcome, StageEdge, StagePerf } from "../../contract/index.ts";
import { fmtPct } from "../../lib/format.ts";
import { SAMPLE_GATES } from "../sentinel-stats/statsModel.ts";

/** 与同期基准比较的文字。取不到一律写破折号或说明原因，绝不当成 0。 */

/** "比 BTC 多 1.08%" / "比 BTC 少 0.72%"；差值是百分点。 */
export function gapText(base: "BTC" | "同所", diff: number | null): string {
  const head = base === "BTC" ? "比 BTC " : "比同所";
  if (diff === null) return `${head.trimEnd()} —`;
  const size = fmtPct(Math.abs(diff), { signed: false });
  if (Number.parseFloat(size) === 0) return `${head}持平`;
  return `${head}${diff > 0 ? "多" : "少"} ${size}`;
}

export interface BenchmarkText {
  readonly lines: readonly string[];
  readonly title: string;
}

/** 一条信号在一个窗口上比同期多还是少；没有基准时只有一行「同期基准 —」。 */
export function outcomeBenchmark(outcome: Outcome): BenchmarkText {
  const { ret_pct: ret, btc_ret_pct: btc, peers_ret_pct: peers } = outcome;
  if (btc === null && peers === null) {
    return { lines: ["同期基准 —"], title: "没有取到同一窗口里 BTC 与同所的收益" };
  }
  return {
    lines: [
      gapText("BTC", btc === null ? null : ret - btc),
      gapText("同所", peers === null ? null : ret - peers),
    ],
    title: `同一窗口：BTC ${fmtPct(btc)}，同所等权 ${fmtPct(peers)}`,
  };
}

/** 某个窗口相对两种基准的差；旧快照没有为 null。 */
export function edgeOf(perf: StagePerf, hours: number): StageEdge | null {
  return perf.edges.find((edge) => edge.window_h === hours) ?? null;
}

/** 一个阶段在一个窗口上平均比同期多还是少。 */
export function edgeBenchmark(edge: StageEdge | null): BenchmarkText {
  if (edge === null) return { lines: ["同期基准 —"], title: "这份快照没有记录同期基准" };
  const count = `两种基准都取到的 ${edge.n} 次`;
  if (edge.vs_btc_pct === null && edge.vs_peers_pct === null) {
    return { lines: ["同期基准 样本不足"], title: `${count}，不满 ${SAMPLE_GATES.minN} 次不比较` };
  }
  return { lines: [gapText("BTC", edge.vs_btc_pct), gapText("同所", edge.vs_peers_pct)], title: count };
}
