import "./infotip.css";

import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode, RefObject } from "react";
import { createPortal } from "react-dom";

import { placeTip } from "./tipPlacement.ts";

/** 打开期间：按 Esc、点别处、滚动或转屏都收起。 */
function useDismiss(triggerRef: RefObject<HTMLElement | null>, open: boolean, close: () => void): void {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: globalThis.KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      // 只收起说明：外面的抽屉也听 Esc，不能一起关掉。
      event.stopImmediatePropagation();
      close();
    };
    const onPointer = (event: PointerEvent): void => {
      if (event.target instanceof Node && triggerRef.current?.contains(event.target) === true) return;
      close();
    };
    window.addEventListener("keydown", onKey, { capture: true });
    window.addEventListener("pointerdown", onPointer, { capture: true });
    window.addEventListener("scroll", close, { capture: true, passive: true });
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("keydown", onKey, { capture: true });
      window.removeEventListener("pointerdown", onPointer, { capture: true });
      window.removeEventListener("scroll", close, { capture: true });
      window.removeEventListener("resize", close);
    };
  }, [close, open, triggerRef]);
}

interface TipBoxProps {
  readonly id: string;
  readonly text: string;
  readonly triggerRef: RefObject<HTMLElement | null>;
}

function TipBox({ id, text, triggerRef }: TipBoxProps) {
  const boxRef = useRef<HTMLDivElement>(null);
  // 在绘制之前就摆好，不会先在角上闪一下。
  useLayoutEffect(() => {
    const [box, trigger] = [boxRef.current, triggerRef.current];
    if (box === null || trigger === null) return;
    const viewport = { width: document.documentElement.clientWidth, height: window.innerHeight };
    const { left, top } = placeTip(trigger.getBoundingClientRect(), box.getBoundingClientRect(), viewport);
    box.style.setProperty("--tip-left", `${left}px`);
    box.style.setProperty("--tip-top", `${top}px`);
  }, [triggerRef, text]);
  return (
    <div ref={boxRef} className="tipbox" id={id} role="tooltip">
      {text}
    </div>
  );
}

export interface InfoTipProps {
  /** 说明文字；没有时原样显示内容，不多出一个可聚焦的点。 */
  readonly text: string | undefined;
  /** 悬停提示：默认由外层元素带；没有外层元素、或要让这几个字自己带着时才给。 */
  readonly title?: string;
  /** 触发处自己就是一个标签时给它的样式。 */
  readonly className?: string;
  /** 触发处的文字，通常是指标名或表头。 */
  readonly children: ReactNode;
}

/**
 * 点按看说明：手机上没有悬停，浏览器自带的 title 提示在那里永远看不到。
 * 点一下、或用键盘聚焦后按回车 / 空格打开，再按一次、按 Esc、点别处都收起。
 * 桌面悬停仍用 title，通常在外层元素上（保留即可），两者文字相同。
 *
 * 触发处用普通文字而不是 <button>：按钮会变成不可断开的一整块，放进现有版式会改变换行。
 */
export function InfoTip({ text, title, className, children }: InfoTipProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLSpanElement>(null);
  const boxId = useId();
  const close = useCallback((): void => {
    setOpen(false);
  }, []);
  useDismiss(triggerRef, open, close);
  if (text === undefined || text === "") return children;
  const toggle = (): void => {
    setOpen((current) => !current);
  };
  const onKeyDown = (event: KeyboardEvent): void => {
    if (event.key !== "Enter" && event.key !== " ") return;
    // 空格会滚动页面；按住不放时不反复开关。
    event.preventDefault();
    if (!event.repeat) toggle();
  };
  return (
    <>
      <span
        ref={triggerRef}
        className={className === undefined ? "tip" : `tip ${className}`}
        role="button"
        tabIndex={0}
        title={title}
        aria-expanded={open}
        aria-description={text}
        aria-describedby={open ? boxId : undefined}
        onClick={toggle}
        onKeyDown={onKeyDown}
        onBlur={close}
      >
        {children}
      </span>
      {open ? createPortal(<TipBox id={boxId} text={text} triggerRef={triggerRef} />, document.body) : null}
    </>
  );
}
