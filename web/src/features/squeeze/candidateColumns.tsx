import type { ReactNode } from "react";

import { Num, Pct } from "../../components/Num.tsx";
import type { SqueezeCandidate, SqueezeRules } from "../../contract/index.ts";
import { fmtPrice, fmtRatio, fmtUsdM } from "../../lib/format.ts";
import { FundingCell, ScoreCell, StageCell } from "./candidateCells.tsx";
import type { SortKey } from "./sorting.ts";

export interface CandidateColumn {
  readonly key: SortKey;
  readonly label: string;
  /** 列头悬停说明。 */
  readonly hint: string;
  readonly align: "left" | "right";
  readonly render: (candidate: SqueezeCandidate, rules: SqueezeRules) => ReactNode;
}

function plain(text: string, missing: boolean): ReactNode {
  return <Num tone={missing ? "na" : "flat"}>{text}</Num>;
}

/** 总榜的数据列（不含最左的合约列与最右的展开列）。 */
export const CANDIDATE_COLUMNS: readonly CandidateColumn[] = [
  {
    key: "stage_code",
    label: "阶段",
    hint: "按规则判定的阶段，以及停留了多久（从雷达看到它算起，入围深扫之前的不算）；没写时长的，是没有进入时刻的记录",
    align: "left",
    render: (c) => <StageCell c={c} />,
  },
  {
    key: "squeeze_score",
    label: "总分",
    hint: "六因子合计，色条为各因子得分构成",
    align: "left",
    render: (c, rules) => <ScoreCell c={c} rules={rules} />,
  },
  { key: "price", label: "价格", hint: "最新价", align: "right", render: (c) => plain(fmtPrice(c.price), false) },
  {
    key: "chg_4h_pct",
    label: "4h",
    hint: "近 4 小时涨跌幅：优先用雷达自己记下的 4 小时前的价格（相差不超过 15 分钟）；没有时按 4 小时 K 线估算，急涨急跌时会差几个点",
    align: "right",
    render: (c) => <Pct value={c.chg_4h_pct} />,
  },
  { key: "chg_24h_pct", label: "24h", hint: "24 小时涨跌幅", align: "right", render: (c) => <Pct value={c.chg_24h_pct} /> },
  { key: "vol_24h_m", label: "成交额", hint: "24 小时成交额", align: "right", render: (c) => plain(fmtUsdM(c.vol_24h_m), false) },
  { key: "oi_m", label: "OI", hint: "未平仓合约价值", align: "right", render: (c) => plain(fmtUsdM(c.oi_m), c.oi_m === null) },
  {
    key: "oi_vol_ratio",
    label: "OI/额",
    hint: "OI ÷ 24h 成交额，越小换手越充分",
    align: "right",
    render: (c) => plain(fmtRatio(c.oi_vol_ratio, 3), c.oi_vol_ratio === null),
  },
  {
    key: "doi_24h_pct",
    label: "ΔOI 24h",
    hint: "OI 24 小时变化，按美元价值算，含价格涨跌",
    align: "right",
    render: (c) => <Pct value={c.doi_24h_pct} digits={1} />,
  },
  {
    key: "doi_48h_pct",
    label: "ΔOI 48h",
    hint: "OI 48 小时变化，按美元价值算，含价格涨跌",
    align: "right",
    render: (c) => <Pct value={c.doi_48h_pct} digits={1} />,
  },
  { key: "funding_pct", label: "费率", hint: "单期资金费率 / 结算周期", align: "right", render: (c) => <FundingCell c={c} /> },
  {
    key: "basis_pct",
    label: "基差",
    hint: "标记价相对指数价的偏离。指数由交易所给出；个别合约的指数只取自己的合约价，这时基差恒接近 0，不能说明没有脱节",
    align: "right",
    render: (c) => <Pct value={c.basis_pct} />,
  },
  {
    key: "ls_div",
    label: "筹码背离",
    hint: "大户多空比 ÷ 全体多空比",
    align: "right",
    render: (c) => plain(fmtRatio(c.ls_div), c.ls_div === null),
  },
  {
    key: "taker_bs",
    label: "主动买卖",
    hint: "主动买入量 ÷ 主动卖出量",
    align: "right",
    render: (c) => plain(fmtRatio(c.taker_bs), c.taker_bs === null),
  },
  { key: "dd_7d_pct", label: "7 日回撤", hint: "相对近 7 日高点的回撤", align: "right", render: (c) => <Pct value={c.dd_7d_pct} digits={1} /> },
  {
    key: "max_3d_30d_pct",
    label: "30 日基因",
    hint: "近 30 日内最大的 3 日涨幅",
    align: "right",
    render: (c) => <Pct value={c.max_3d_30d_pct} digits={1} plain />,
  },
];
