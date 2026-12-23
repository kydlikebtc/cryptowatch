import { useCallback, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";

import { SentinelStatsDrawer } from "./SentinelStatsDrawer.tsx";
import { SentinelStatsContext } from "./statsHostContext.ts";
import type { SentinelStatsApi } from "./statsHostContext.ts";
import type { StatsKey } from "./statsModel.ts";
import { useRuleStats } from "./useRuleStats.ts";

interface Opened {
  readonly event: StatsKey;
  readonly opener: HTMLElement;
}

interface OpenDrawerProps {
  readonly event: StatsKey;
  readonly nowMs: number;
  readonly onClose: () => void;
}

function OpenDrawer({ event, nowMs, onClose }: OpenDrawerProps) {
  const view = useRuleStats(event, nowMs);
  if (view === null) return null;
  // 挂到 body 上：抽屉不该继承事件列表里的小字号与等宽字体。
  return createPortal(<SentinelStatsDrawer event={event} view={view} nowMs={nowMs} onClose={onClose} />, document.body);
}

export interface SentinelStatsHostProps {
  readonly nowMs: number;
  readonly className?: string;
  readonly children: ReactNode;
}

/**
 * 「哨兵体检」抽屉的宿主，包在事件列表外面，抽屉只有一份。列表只留最近几十条，
 * 新事件会把旧的挤出去：抽屉要是长在条目里，看到一半就会跟着消失。
 */
export function SentinelStatsHost({ nowMs, className, children }: SentinelStatsHostProps) {
  const [opened, setOpened] = useState<Opened | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const api = useMemo<SentinelStatsApi>(
    () => ({
      open: (event, opener) => {
        setOpened({ event, opener });
      },
    }),
    [],
  );
  const opener = opened?.opener;
  const close = useCallback((): void => {
    setOpened(null);
    // 点开它的那条事件可能已经不在列表里了：焦点退回列表所在的卡片，不能丢到页面开头。
    (opener?.isConnected ? opener : rootRef.current)?.focus();
  }, [opener]);
  return (
    <SentinelStatsContext value={api}>
      <div ref={rootRef} className={className} tabIndex={-1}>
        {children}
      </div>
      {opened === null ? null : <OpenDrawer event={opened.event} nowMs={nowMs} onClose={close} />}
    </SentinelStatsContext>
  );
}
