import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";

export interface DrawerProps {
  readonly title: string;
  /** 标题右侧的补充说明。 */
  readonly meta?: ReactNode;
  readonly onClose: () => void;
  readonly children: ReactNode;
}

/**
 * 右侧抽屉（模态）：打开时焦点落在关闭按钮上，按 Esc、点遮罩或点关闭按钮都能关。
 * 关闭后把焦点还给谁由调用方决定（它才知道是哪个按钮打开的）。
 */
export function Drawer({ title, meta, onClose, children }: DrawerProps) {
  const headingId = useId();
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeRef.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [onClose]);
  return (
    <div className="drawer">
      <div className="drawer__backdrop" data-testid="drawer-backdrop" onClick={onClose} />
      <div className="drawer__panel" role="dialog" aria-modal="true" aria-labelledby={headingId}>
        <div className="drawer__head">
          <h2 className="drawer__title" id={headingId}>
            {title}
          </h2>
          {meta ? <span className="drawer__meta">{meta}</span> : null}
          <button ref={closeRef} type="button" className="btn btn--mini drawer__close" onClick={onClose}>
            关闭
          </button>
        </div>
        <div className="drawer__body">{children}</div>
      </div>
    </div>
  );
}
