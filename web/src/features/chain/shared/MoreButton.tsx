export interface MoreButtonProps {
  readonly total: number;
  readonly collapsed: number;
  readonly expanded: boolean;
  readonly onToggle: () => void;
  /** 条目的叫法，例如「条动向」。 */
  readonly unit: string;
}

/** 长列表的展开 / 收起按钮；条目不多时不出现。 */
export function MoreButton({ total, collapsed, expanded, onToggle, unit }: MoreButtonProps) {
  if (total <= collapsed) return null;
  return (
    <button type="button" className="btn btn--mini cmore" aria-expanded={expanded} onClick={onToggle}>
      {expanded ? "收起" : `显示全部 ${total} ${unit}`}
    </button>
  );
}
