import type { LiqEstBlock } from "../../../contract/index.ts";
import { fmtDateTime, fmtPct } from "../../../lib/format.ts";
import { BlockPanel } from "../../terminal/BlockPanel.tsx";
import { EvidenceTag, WhyMissing } from "../shared/Evidence.tsx";
import { UnavailableList } from "../shared/UnavailableList.tsx";
import { venueList } from "../text.ts";
import { ProfileView } from "./BandList.tsx";
import { calibrationText, mmrText } from "./liqEstModel.ts";
import type { CalibrationText } from "./liqEstModel.ts";
import { SweptBands } from "./SweptBands.tsx";

/** 醒目横幅：先说清这是模型、有没有校准，再看数字。 */
function ModelBanner({ text, asOfMs }: { readonly text: CalibrationText; readonly asOfMs: number | null }) {
  return (
    <div className={text.calibrated ? "ebanner" : "ebanner ebanner--raw"} role="note" data-testid="liq-est-banner">
      <EvidenceTag kind="model" />
      <strong className="ebanner__label">{text.label}</strong>
      <span className="ebanner__detail">
        {text.detail}
        {asOfMs === null ? "" : `（上次校准 ${fmtDateTime(asOfMs)}）`}
      </span>
    </div>
  );
}

function LiqEstBody({ block }: { readonly block: LiqEstBlock }) {
  const text = calibrationText(block.calibration);
  const ready = block.venues_used.length > 0;
  return (
    <div className="cstack">
      <ModelBanner text={text} asOfMs={block.calibration.as_of_ms} />
      {ready ? (
        <div className="eprofs">
          {block.profiles.map((profile) => (
            <ProfileView key={profile.id} profile={profile} price={block.price} calibrated={text.calibrated} />
          ))}
        </div>
      ) : (
        <WhyMissing>积累中：OI 历史还没覆盖模型窗口，或行情库暂时读不到，够了会自动出图</WhyMissing>
      )}
      <div className="cstack">
        <h3 className="ctitle">
          已扫的估算带 <span className="tone-na">模型预计 vs 实际强平</span>
        </h3>
        <SweptBands rows={block.swept} calibrated={text.calibrated} ready={ready} />
      </div>
      <UnavailableList items={block.unavailable} />
    </div>
  );
}

function liqEstNote(block: LiqEstBlock): string {
  const mmr = block.profiles[0]?.mmr ?? [];
  const inputs =
    block.venues_used.length === 0
      ? ""
      : `输入 ${venueList(block.venues_used)} 永续的 OI；维持保证金率 ${mmrText(mmr)}；大级别档的模型在场名义额约为这些场所 OI 的 ${fmtPct(block.model_share_pct, { digits: 0, signed: false })}。`;
  return `${block.disclaimer}。${inputs}不含 Hyperliquid（它有逐户实测）。全部参数为自定基线（${block.rule_version}）。`;
}

/** 清算估算带：两档参数的估算带、已扫带的预计 / 实际对照。订阅 liq_est 块。 */
export function LiqEstCard() {
  return (
    <BlockPanel name="liq_est" card="liqEst" title="清算估算带 · 模型" className="panel--est" note={liqEstNote}>
      {(block) => <LiqEstBody block={block} />}
    </BlockPanel>
  );
}
