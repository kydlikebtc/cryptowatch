import { useEffect } from "react";

import { useBlock } from "../../app/hooks.ts";
import type { CexPositionsBlock, HlPositionsBlock, LiqEstBlock } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";

const log = createLogger("features.chain");

/** 排查「为什么这张图是空的」所需的读数；只在取值变化时记一条。 */
export function hlDiagnostics(block: HlPositionsBlock) {
  return {
    coverageState: block.coverage.state,
    hasMap: block.liq_map !== null,
    hasMagnet: (block.liq_map?.magnet ?? null) !== null,
    hasBands: block.cost_bands !== null,
    failingSources: block.data_health.filter((s) => !s.ok).map((s) => s.source),
  };
}

export function cexDiagnostics(block: CexPositionsBlock) {
  return {
    venues: block.batches.map((v) => `${v.venue}:${v.state}`),
    consensus: block.tilt.consensus.label,
    unavailable: block.unavailable.map((item) => item.id),
  };
}

export function liqEstDiagnostics(block: LiqEstBlock) {
  return {
    calibration: block.calibration.status,
    venuesUsed: block.venues_used,
    // 契约规定未校准时金额恒为 null；真出现了说明服务端越界，页面不显示但要留痕
    leakedAmounts:
      block.calibration.status === "calibrated"
        ? 0
        : block.profiles.flatMap((p) => p.bands).filter((b) => b.amount_m !== null).length,
  };
}

function useLogOnChange(event: string, state: Readonly<Record<string, unknown>> | null): void {
  const key = state === null ? null : JSON.stringify(state);
  useEffect(() => {
    if (key !== null) log.info(event, JSON.parse(key) as Record<string, unknown>);
  }, [event, key]);
}

/** 链上三个块的状态变化写进结构化日志（覆盖状态、积累中的场所、校准状态、越界金额）。 */
export function useChainDiagnostics(): void {
  const hl = useBlock("hl_positions").envelope;
  const cex = useBlock("cex_positions").envelope;
  const liq = useBlock("liq_est").envelope;
  const liqState = liq === null ? null : liqEstDiagnostics(liq.payload);
  useLogOnChange("hl.state", hl === null ? null : hlDiagnostics(hl.payload));
  useLogOnChange("cex.state", cex === null ? null : cexDiagnostics(cex.payload));
  useLogOnChange("liq_est.state", liqState);
  const leaked = liqState?.leakedAmounts ?? 0;
  useEffect(() => {
    if (leaked > 0) log.warn("liq_est.uncalibrated_amounts", { bands: leaked });
  }, [leaked]);
}
