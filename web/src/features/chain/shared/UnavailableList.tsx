import type { UnavailableItem } from "../../../contract/index.ts";

const TAGS = [
  ["venue_disabled:", "已停用"],
  ["venue_stale:", "断更"],
] as const;

function tagOf(id: string): string {
  return TAGS.find(([prefix]) => id.startsWith(prefix))?.[1] ?? "未接入";
}

/** 未接入 / 已停用 / 数据断更的条目：写明原因，不留空洞。 */
export function UnavailableList({ items }: { readonly items: readonly UnavailableItem[] }) {
  if (items.length === 0) return null;
  return (
    <ul className="cna" aria-label="未接入的数据">
      {items.map((item) => (
        <li key={item.id} className="cna__item" data-testid={`unavailable-${item.id}`}>
          <span>{item.title}</span>
          <span className="ptag ptag--soon">{tagOf(item.id)}</span>
          <span className="tone-na">{item.reason}</span>
        </li>
      ))}
    </ul>
  );
}
