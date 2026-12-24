import type { ReactNode } from "react";

import { IsolatedCards } from "../../components/IsolatedCards.tsx";
import { useBlockView } from "../terminal/blockMeta.ts";
import { CexBatchesCard } from "./cex/CexBatchesCard.tsx";
import { CexTiltCard } from "./cex/CexTiltCard.tsx";
import { HlCostBandsCard } from "./hl/HlCostBandsCard.tsx";
import { HlCoverageCard } from "./hl/HlCoverageCard.tsx";
import { HlLiqEventsCard } from "./hl/HlLiqEventsCard.tsx";
import { HlLiqMapCard } from "./hl/HlLiqMapCard.tsx";
import { HlQuadrantsCard } from "./hl/HlQuadrantsCard.tsx";
import { HlSmartFlowCard } from "./hl/HlSmartFlowCard.tsx";
import { LiqEstCard } from "./liqest/LiqEstCard.tsx";
import { EvidenceTag } from "./shared/Evidence.tsx";
import type { EvidenceKind } from "./shared/Evidence.tsx";
import { useChainDiagnostics } from "./useChainDiagnostics.ts";

interface GroupProps {
  readonly title: string;
  readonly kind: EvidenceKind;
  readonly hint: string;
  readonly children: ReactNode;
}

function Group({ title, kind, hint, children }: GroupProps) {
  return (
    <div className={`cgroup cgroup--${kind}`} role="group" aria-label={title}>
      <div className="cgroup__head">
        <EvidenceTag kind={kind} />
        <strong className="cgroup__title">{title}</strong>
        <span className="cgroup__hint">{hint}</span>
      </div>
      {children}
    </div>
  );
}

/** 数据署名（用了需要署名的种子数据时由块下发），放在 HL 卡组页脚。 */
function Attributions({ items }: { readonly items: readonly string[] }) {
  if (items.length === 0) return null;
  return (
    <p className="cgroup__attr" data-testid="chain-attributions">
      数据署名：{items.join("；")}
    </p>
  );
}

/**
 * Hyperliquid 持仓层卡组（逐户实测）。块还没有数据时只留覆盖率一张卡说明原因，
 * 免得六张卡重复同一句「暂无数据」。
 */
export function HlPositionsGroup() {
  const { payload } = useBlockView("hl_positions");
  return (
    <Group title="Hyperliquid 持仓层" kind="measured" hint="链上可查的真实仓位，逐个地址查询；只覆盖被追踪的地址">
      <IsolatedCards>
        <HlCoverageCard />
      </IsolatedCards>
      {payload === null ? null : (
        <div className="cgroup__cols">
          <div className="cgroup__col">
            <IsolatedCards>
              <HlLiqMapCard />
              <HlCostBandsCard />
              <HlLiqEventsCard />
            </IsolatedCards>
          </div>
          <div className="cgroup__col">
            <IsolatedCards>
              <HlQuadrantsCard />
              <HlSmartFlowCard />
            </IsolatedCards>
          </div>
        </div>
      )}
      <Attributions items={payload?.attributions ?? []} />
    </Group>
  );
}

/** 交易所估算层卡组：估算批次、大户倾向（比例）、清算估算带（模型）。 */
export function CexEstimatesGroup() {
  return (
    <Group title="交易所估算层" kind="estimate" hint="交易所不公开逐户持仓，以下由公开的聚合数据推算，不是真实持仓">
      <IsolatedCards>
        <CexBatchesCard />
      </IsolatedCards>
      <div className="cgroup__cols">
        <IsolatedCards>
          <CexTiltCard />
          <LiqEstCard />
        </IsolatedCards>
      </div>
    </Group>
  );
}

/** 终端页的链上持仓区块：实测在前、估算在后，两组分开摆。 */
export function ChainSection() {
  useChainDiagnostics();
  return (
    <section className="chain" aria-label="链上持仓">
      <HlPositionsGroup />
      <CexEstimatesGroup />
    </section>
  );
}
