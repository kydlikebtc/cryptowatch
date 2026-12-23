import type { ReactNode } from "react";

export interface StateViewProps {
  readonly kind: "loading" | "empty" | "error" | "no_data";
  readonly title: string;
  readonly detail?: ReactNode;
  readonly action?: ReactNode;
  /** 整页状态用大号留白，面板内用紧凑样式。 */
  readonly size?: "page" | "inline";
}

const GLYPH: Readonly<Record<StateViewProps["kind"], string>> = {
  loading: "",
  empty: "∅",
  error: "!",
  no_data: "…",
};

/** 加载中 / 空 / 出错 / 无数据 的统一展示。 */
export function StateView({ kind, title, detail, action, size = "inline" }: StateViewProps) {
  return (
    <div
      className={`state state--${kind} state--${size}`}
      role={kind === "error" ? "alert" : "status"}
      aria-busy={kind === "loading"}
    >
      {kind === "loading" ? (
        <span className="state__spinner" aria-hidden="true" />
      ) : (
        <span className="state__glyph" aria-hidden="true">
          {GLYPH[kind]}
        </span>
      )}
      <p className="state__title">{title}</p>
      {detail ? <p className="state__detail">{detail}</p> : null}
      {action ? <div className="state__action">{action}</div> : null}
    </div>
  );
}
