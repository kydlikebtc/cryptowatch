import { useId, useRef } from "react";
import type { KeyboardEvent, ReactNode } from "react";

export interface TabItem<K extends string> {
  readonly key: K;
  readonly label: string;
  readonly badge?: string;
}

export interface TabsProps<K extends string> {
  readonly label: string;
  readonly items: readonly TabItem<K>[];
  readonly active: K;
  readonly onChange: (key: K) => void;
  /** 当前标签页的内容。 */
  readonly children: ReactNode;
}

interface TabButtonProps {
  readonly item: TabItem<string>;
  readonly baseId: string;
  readonly selected: boolean;
  readonly onSelect: () => void;
}

function TabButton({ item, baseId, selected, onSelect }: TabButtonProps) {
  return (
    <button
      type="button"
      role="tab"
      id={`${baseId}-tab-${item.key}`}
      data-tab={item.key}
      className="tabs__tab"
      aria-selected={selected}
      aria-controls={`${baseId}-panel`}
      tabIndex={selected ? 0 : -1}
      onClick={onSelect}
    >
      {item.label}
      {item.badge ? (
        <span className="tabs__badge" aria-hidden="true">
          {item.badge}
        </span>
      ) : null}
    </button>
  );
}

/** 符合 WAI-ARIA 的标签页：左右方向键切换，只有当前标签可 Tab 聚焦。 */
export function Tabs<K extends string>({ label, items, active, onChange, children }: TabsProps<K>) {
  const baseId = useId();
  const listRef = useRef<HTMLDivElement>(null);

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    const index = items.findIndex((item) => item.key === active);
    const next = items[(index + step + items.length) % items.length];
    if (!next) return;
    onChange(next.key);
    listRef.current?.querySelector<HTMLElement>(`[data-tab="${next.key}"]`)?.focus();
  };

  return (
    <div className="tabs">
      <div className="tabs__list" role="tablist" aria-label={label} ref={listRef} onKeyDown={onKeyDown}>
        {items.map((item) => (
          <TabButton
            key={item.key}
            item={item}
            baseId={baseId}
            selected={item.key === active}
            onSelect={() => {
              onChange(item.key);
            }}
          />
        ))}
      </div>
      <div
        className="tabs__panel"
        role="tabpanel"
        id={`${baseId}-panel`}
        aria-labelledby={`${baseId}-tab-${active}`}
      >
        {children}
      </div>
    </div>
  );
}
