import type { ReactNode } from "react";

/**
 * 数据的性质。实测 = 逐户观测；估算 / 模型 = 由公开聚合数据推算；比例 = 交易所公开的比例统计。
 * 四种都用文字写明，再配不同的外框与填充：实测为实线实心，推算类一律虚线斜纹，不单靠颜色区分。
 */
export type EvidenceKind = "measured" | "estimate" | "ratio" | "model";

const KIND_TEXT: Readonly<Record<EvidenceKind, string>> = {
  measured: "实测",
  estimate: "估算",
  ratio: "比例统计",
  model: "模型",
};

export function EvidenceTag({ kind }: { readonly kind: EvidenceKind }) {
  return <span className={`evid__tag evid__tag--${kind}`}>{KIND_TEXT[kind]}</span>;
}

/** 卡片正文第一行：这张卡的数据是什么性质、从哪来。 */
export function EvidenceLine({ kind, children }: { readonly kind: EvidenceKind; readonly children: ReactNode }) {
  return (
    <p className="evid" data-testid="evidence">
      <EvidenceTag kind={kind} />
      <span>{children}</span>
    </p>
  );
}

/** 某张图 / 某个数为 null 时的说明：写原因，不留空洞，也不显示 0。 */
export function WhyMissing({ children }: { readonly children: ReactNode }) {
  return (
    <p className="cwhy" role="note">
      {children}
    </p>
  );
}
