import type { ReactNode } from "react";

import type { HlPositionsBlock, LiqMagnet } from "../../../contract/index.ts";
import { confirmedMsOf } from "../../../data/blockStore.ts";
import { fmtAge, fmtPct, fmtUsdM } from "../../../lib/format.ts";
import { fmtLevel, fmtSigned } from "../../../lib/formatMarket.ts";
import { useReplaying } from "../../replay/replayContext.ts";
import { useBlockView } from "../../terminal/blockMeta.ts";
import type { BlockView } from "../../terminal/blockMeta.ts";
import { DirMark } from "../../terminal/DirMark.tsx";
import { KpiCell } from "../../terminal/KpiCell.tsx";
import { magnetMissingReason } from "./hlModel.ts";
import { MAGNET_DIR, MAGNET_TEXT } from "./magnet.ts";

const LABEL = "HL 清算磁力";
const TITLE =
  "现价上下一定范围内，被追踪仓位的待清算额哪一侧更重（实测，只含被追踪地址；偏向门槛为自定基线）。上方空头更重时为正";

function coverageText(block: HlPositionsBlock): string {
  return `覆盖率 ${fmtPct(block.coverage.pct, { digits: 1, signed: false })}`;
}

/** 块还没到时的一句话原因。 */
function emptyText(
  view: BlockView<"hl_positions">,
  replaying: boolean,
): { readonly value: string; readonly sub: string } {
  const { status, error } = view.state;
  if (status === "no_data" && replaying) return { value: "暂无数据", sub: "该时刻没有快照" };
  if (status === "no_data") return { value: "暂无数据", sub: "链上持仓服务还没有推送" };
  if (status === "error") return { value: "加载失败", sub: error ?? "未知错误" };
  return { value: "加载中", sub: "正在加载 HL 持仓层" };
}

interface WhyProps {
  readonly value: string;
  readonly sub: string;
  readonly tag?: ReactNode;
}

function Why({ value, sub, tag }: WhyProps) {
  return (
    <KpiCell
      label={LABEL}
      title={TITLE}
      tag={tag}
      value={<span className="ckpi__why">{value}</span>}
      sub={<span>{sub}</span>}
    />
  );
}

/** 延迟 / 过期的标记：KPI 条没有标题栏，只能挂在标签右侧。 */
function AgeTag({ view }: { readonly view: BlockView<"hl_positions"> }) {
  const { level, nowMs, state } = view;
  if (state.envelope === null || level === null || level === "fresh") {
    return <span className="ptag">实测</span>;
  }
  const text = level === "stale" ? "数据过期" : "数据延迟";
  const age = fmtAge(nowMs - (confirmedMsOf(state) ?? state.envelope.generated_ms));
  return (
    <span className={level === "stale" ? "ptag ptag--bad" : "ptag ptag--delayed"} role="status" title={`最后更新于 ${age}`}>
      {text}
    </span>
  );
}

function MagnetSub({ magnet, block }: { readonly magnet: LiqMagnet; readonly block: HlPositionsBlock }) {
  return (
    <>
      <span>
        上方 <span className="num">{fmtUsdM(magnet.up_w_m)}</span> @ <span className="num">{fmtLevel(magnet.up_px)}</span>
      </span>
      <span>
        下方 <span className="num">{fmtUsdM(magnet.dn_w_m)}</span> @ <span className="num">{fmtLevel(magnet.dn_px)}</span>
      </span>
      <span>{coverageText(block)}</span>
    </>
  );
}

/**
 * KPI 条里的「HL 清算磁力」一格：偏向、上下两侧待清算额与最重档位、覆盖率。
 * 算不出来时写原因，不写 0，也不当成「均衡」；数据过期时去掉方向色条。
 */
export function HlMagnetKpi() {
  const view = useBlockView("hl_positions");
  const replaying = useReplaying();
  const block = view.payload;
  if (block === null) return <Why {...emptyText(view, replaying)} />;
  const magnet = block.liq_map?.magnet ?? null;
  if (magnet === null) {
    const reason = block.coverage.state !== "census" && block.liq_map === null ? "本轮没有算出" : null;
    const value = reason ?? magnetMissingReason(block.coverage).short;
    return <Why value={value} sub={coverageText(block)} tag={<AgeTag view={view} />} />;
  }
  const dir = MAGNET_DIR[magnet.label];
  const accent = view.level === "stale" || dir === 0 ? {} : { accent: dir === 1 ? ("up" as const) : ("down" as const) };
  return (
    <KpiCell
      label={LABEL}
      title={TITLE}
      tag={<AgeTag view={view} />}
      {...accent}
      value={
        <>
          <DirMark dir={dir} /> {fmtSigned(magnet.bias, 2)}
          <span className="ckpi__word">{MAGNET_TEXT[magnet.label]}</span>
        </>
      }
      sub={<MagnetSub magnet={magnet} block={block} />}
    />
  );
}
