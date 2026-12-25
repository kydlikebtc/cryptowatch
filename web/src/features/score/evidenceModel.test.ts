import { describe, expect, it } from "vitest";

import type { EvidenceWindow, FactorRow, ScorerEvidence, ShadowTrack, VersionTrack } from "../../contract/index.ts";
import { parseEnvelope } from "../../contract/index.ts";
import { blockFixture, rawLegacyFixture } from "../../test/fixtures.ts";
import {
  agreeText,
  evidenceLegend,
  evidenceStatus,
  factorEvidence,
  hasEvidence,
  keyWindow,
  parallelText,
  scorerEvidenceText,
  trackLines,
} from "./evidenceModel.ts";

const block = blockFixture("score").payload;
const old = parseEnvelope("score", rawLegacyFixture("score-1.0")).payload;
const track = block.shadow_track!;

function factor(id: string): FactorRow {
  return block.factors.find((row) => row.id === id)!;
}

function windowOf(patch: Partial<EvidenceWindow>): EvidenceWindow {
  return { window_h: 24, ic: 0.01, t_adj: 0.7, n_eff: 1000, same_sign_folds: 9, folds: 18, passed_fdr: false, ...patch };
}

function rows(patch: Partial<VersionTrack>): ShadowTrack {
  return { ...track, rows: [{ ...track.rows[0], ...patch }, track.rows[1]] };
}

describe("下结论的窗口", () => {
  it("过了校正的里面取 t 值最大的，正负都算", () => {
    const cells = [windowOf({ window_h: 4, t_adj: -3.5, passed_fdr: true }), windowOf({ t_adj: 2.6, passed_fdr: true })];
    expect(keyWindow([...cells, windowOf({ window_h: 72, t_adj: 9 })])?.window_h).toBe(4);
  });

  it("一个都没过看 24 小时；没有 24 小时看最长的；没有窗口就没有", () => {
    expect(keyWindow([windowOf({ window_h: 4, t_adj: 1.9 }), windowOf({})])?.window_h).toBe(24);
    expect(keyWindow([windowOf({ window_h: 4 }), windowOf({ window_h: 72 })])?.window_h).toBe(72);
    expect(keyWindow([])).toBeNull();
  });
});

describe("因子表的「长历史检验」", () => {
  it.each([
    ["F_zspot_24h", "方向相反", "24h IC −0.052 · 15/18 折同号"],
    ["F_zperp_24h", "不显著", "24h IC +0.013 · 10/18 折同号"],
    ["P_funding_8h", "支持", "24h IC −0.047 · 15/18 折同号"],
    ["O_dvol_pct", "有关联", "没有预设方向 · 72h IC +0.066 · 15/18 折同号"],
    ["P_oi_chg_24h", "样本不足", "有效样本 38"],
    ["P_funding_disp", "样本不足", null],
    ["O_gex_norm", "未检验", null],
  ] as const)("%s → %s", (id, text, sub) => {
    expect(factorEvidence(factor(id), true)).toMatchObject({ text, sub });
  });

  it("预设方向与计分方向分开看：回测给了方向，规则文件没给，仍写「没有预设方向」", () => {
    const fitted: FactorRow = { ...factor("O_dvol_pct"), sign: 1, weight: 20, points: 20 };
    expect(factorEvidence(fitted, true)).toMatchObject({ text: "有关联", sub: "没有预设方向 · 72h IC +0.066 · 15/18 折同号" });
    expect(factorEvidence({ ...fitted, prior_sign: 1 }, true).text).toBe("支持");
  });

  it("快照没带预设方向：退回看计分方向，与旧页面一致", () => {
    const unknown = { ...factor("O_dvol_pct"), prior_sign: null };
    expect(factorEvidence({ ...unknown, sign: 0 }, true).text).toBe("有关联");
    expect(factorEvidence({ ...unknown, sign: 1 }, true).text).toBe("支持");
  });

  it("折数照块里的写，不当成固定的 18 折", () => {
    const evidence = { verdict: "supports", windows: [windowOf({ passed_fdr: true, same_sign_folds: 10, folds: 17 })] } as const;
    expect(factorEvidence({ ...factor("P_funding_8h"), evidence: { ...evidence, windows: [...evidence.windows] } }, true).sub).toContain("10/17 折同号");
  });

  it("悬停能看到全部窗口与哪个过了校正", () => {
    const { title } = factorEvidence(factor("F_zspot_24h"), true);
    expect(title).toContain("4 小时 IC −0.012（t −0.94，有效样本 7,840，10/18 折同号）");
    expect(title).toContain("24 小时 IC −0.052（t −3.12，有效样本 1,306，15/18 折同号，过了多重检验校正）");
  });

  it("旧快照没带这项数据：写未知，不冒充未检验，更不写 0", () => {
    expect(hasEvidence(block)).toBe(true);
    expect(hasEvidence(old)).toBe(false);
    for (const row of old.factors) expect(factorEvidence(row, hasEvidence(old))).toMatchObject({ text: "未知", sub: null });
  });

  it("图例写出历史的起止；没有起止时不编", () => {
    expect(evidenceLegend(block)).toContain("2022-01-01 至 2025-07-31");
    expect(evidenceLegend({ ...block, live: { ...block.live, evidence: null } })).not.toMatch(/\d{4}-/);
  });
});

describe("一版评分的检验结果", () => {
  const evidence = block.live.evidence!;

  it.each([
    ["supports", "长历史检验显著同向"],
    ["opposite", "长历史检验显著反向"],
    ["not_significant", "长历史检验不显著"],
    ["insufficient", "长历史检验样本不足"],
  ] as const)("状态 %s → %s", (verdict, text) => {
    expect(evidenceStatus({ ...evidence, verdict })).toBe(text);
  });

  it("没有结论写未知", () => {
    expect(evidenceStatus(null)).toBe("长历史检验未知");
    expect(scorerEvidenceText(null)).toBe("没有检验结论");
  });

  it("写出窗口、数字与历史起止", () => {
    expect(scorerEvidenceText(evidence)).toBe(
      "不显著，24 小时 IC −0.017（t −1.03，有效样本 1,306，11/18 折同号）；历史取 2022-01-01 至 2025-07-31",
    );
  });

  it("权重就是在这段历史上定的：必须写明是样本内", () => {
    expect(scorerEvidenceText(block.shadow!.evidence)).toContain("样本内：权重就是在这段历史上定的");
    expect(scorerEvidenceText(evidence)).not.toContain("样本内");
  });

  it("样本不足、没有窗口：只说样本不足", () => {
    const thin: ScorerEvidence = { ...evidence, verdict: "insufficient", windows: [] };
    expect(scorerEvidenceText(thin)).toBe("样本不足；历史取 2022-01-01 至 2025-07-31");
  });
});

describe("影子对照", () => {
  it.each([
    [0, "并行第 1 天 / 60 天"],
    [23, "并行第 24 天 / 60 天"],
    [59, "并行第 60 天 / 60 天"],
    [60, "并行已满 60 天（共 60 天）"],
    [75, "并行已满 60 天（共 75 天）"],
  ])("满了 %i 天 → %s", (days, text) => {
    expect(parallelText({ ...track, days })).toBe(text);
  });

  it("两版并排；样本不足 30 只给个数，不给收益", () => {
    const table = new Map(trackLines(track).map((line) => [line.label, line.cells.map((cell) => cell.text)]));
    expect(table.get("正式格")).toEqual(["139", "139"]);
    expect(table.get("其中没有分数")).toEqual(["0", "4"]);
    expect(table.get("平均覆盖率")).toEqual(["92%", "88%"]);
    expect(table.get("有方向且满 24 小时")).toEqual(["90 格", "27 格"]);
    expect(table.get("顺向 24 小时平均收益")).toEqual(["−0.08%", "样本不足 30"]);
  });

  it("没有覆盖率、够 30 格却没给收益：占位符，不写 0", () => {
    const cells = trackLines(rows({ avg_coverage: null, filled_24h: 30, aligned_ret_24h_pct: null })).map((line) => line.cells[0]);
    expect(cells[2]).toEqual({ text: "—", tone: "na" });
    expect(cells[5]).toEqual({ text: "—", tone: "na" });
  });

  it("分档一致的占比；没有可比的格时说明", () => {
    expect(agreeText(track)).toBe("两版分档相同的格占 71.1%。");
    expect(agreeText({ ...track, agree_pct: 99.7 })).toBe("两版分档相同的格占 99.7%。");
    expect(agreeText({ ...track, agree_pct: null })).toBe("还没有两版都给出分数的格。");
  });
});
