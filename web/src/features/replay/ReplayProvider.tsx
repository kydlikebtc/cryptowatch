import type { ReactNode } from "react";

import { PrefsContext, usePrefs } from "../../app/prefsContext.ts";
import { ServicesContext, useServices } from "../../app/servicesContext.ts";
import type { FetchSnapshotFn } from "../../data/history.ts";
import { ReplayBar } from "./ReplayBar.tsx";
import { ReplayContext } from "./replayContext.ts";
import type { FetchIndexFn } from "./useHistoryIndex.ts";
import {
  useQuietPrefs,
  useReplayControl,
  useReplayServices,
  useReplaySource,
  useResumeLive,
} from "./useReplayMode.ts";

export interface ReplayProviderProps {
  readonly children: ReactNode;
  /** 测试用：替换历史接口。必须是稳定的引用。 */
  readonly fetchSnapshotFn?: FetchSnapshotFn;
  readonly fetchIndexFn?: FetchIndexFn;
}

/**
 * 历史快照回放。放在路由之内、SessionProvider 之外：地址带 `?at=<毫秒>` 时把数据服务换成回放数据源，
 * 会话那一层会随之停掉实时同步并启动回放；卡片只管从服务里取数据，不知道自己在回放。
 */
export function ReplayProvider({ children, fetchSnapshotFn, fetchIndexFn }: ReplayProviderProps) {
  const live = useServices();
  const api = useReplayControl(live.nowMs);
  const { atMs } = api;
  const source = useReplaySource(atMs, live.nowMs, fetchSnapshotFn);
  const services = useReplayServices(live, source, atMs);
  const prefs = useQuietPrefs(usePrefs(), atMs !== null);
  useResumeLive(live, atMs !== null);
  return (
    <ReplayContext value={api}>
      <ServicesContext value={services}>
        <PrefsContext value={prefs}>
          {source !== null && atMs !== null ? (
            <ReplayBar atMs={atMs} api={api} source={source} fetchIndexFn={fetchIndexFn} />
          ) : null}
          {children}
        </PrefsContext>
      </ServicesContext>
    </ReplayContext>
  );
}
