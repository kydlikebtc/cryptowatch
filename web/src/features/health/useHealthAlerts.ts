import { useBlock, useBlocks, useNow } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import type { BlockStatus } from "../../data/blockStore.ts";
import { useReplaying } from "../replay/replayContext.ts";
import { buildHealthAlerts } from "./health.ts";
import type { HealthAlert } from "./health.ts";
import { buildTerminalAlerts } from "./terminalAlerts.ts";

function refreshAlert(id: string, label: string, error: string | null): HealthAlert[] {
  if (error === null) return [];
  return [
    { id: `refresh:${id}`, kind: "refresh", level: "warn", title: `${label} · 刷新失败`, detail: error },
  ];
}

/**
 * 妖币数据在展示，但系统状态块还没有任何数据：数据源是否健康此时无从得知，必须说出来，
 * 否则「没有告警」会被当成「一切正常」。两个块都没数据时页面本身会显示暂无数据，不重复。
 */
function coreMissingAlert(hasSqueeze: boolean, coreStatus: BlockStatus, replaying: boolean): HealthAlert[] {
  if (!hasSqueeze || coreStatus !== "no_data") return [];
  return [
    {
      id: "core:missing",
      kind: "source",
      level: "warn",
      title: "系统状态暂不可用",
      detail: replaying
        ? "该时刻没有系统状态的快照，无法确认当时的数据源健康。"
        : "计算节点还没有上报系统状态，无法确认数据源健康，请谨慎参考当前数据。",
    },
  ];
}

/** 妖币页要在顶部展示的告警：数据年龄、数据源、刷新失败、公告。只订阅 squeeze 与 core 两个块。 */
export function useSqueezeAlerts(): readonly HealthAlert[] {
  const squeeze = useBlock("squeeze");
  const core = useBlock("core");
  const replaying = useReplaying();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return [
    // 妖币雷达没有旧数据时页面本身会显示错误状态，这里不重复；
    // 系统状态没有自己的页面，读不到就必须在这里说出来，否则健康信息会无声缺失。
    ...refreshAlert("squeeze", "妖币雷达", squeeze.envelope === null ? null : squeeze.error),
    ...refreshAlert("core", "系统状态", core.error),
    ...coreMissingAlert(squeeze.envelope !== null, core.status, replaying),
    ...buildHealthAlerts(
      {
        squeeze: squeeze.envelope,
        core: core.envelope,
        nowMs,
        confirmedMs: { squeeze: confirmedMsOf(squeeze), core: confirmedMsOf(core) },
        settling: { squeeze: squeeze.status === "loading", core: core.status === "loading" },
      },
      APP_CONFIG.health,
    ),
  ];
}

/** 终端页要在顶部展示的告警：只汇总终端页订阅的块（见 terminalAlerts.ts）。 */
export function useTerminalAlerts(): readonly HealthAlert[] {
  const states = useBlocks();
  const replaying = useReplaying();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  return buildTerminalAlerts({ states, nowMs, replaying }, APP_CONFIG.health);
}
