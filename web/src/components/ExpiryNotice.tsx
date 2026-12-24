import { useNow } from "../app/hooks.ts";
import { APP_CONFIG } from "../config.ts";
import { useReplaying } from "../features/replay/replayContext.ts";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;

/** 剩余时间的写法：零头一律不算，宁可说少不说多。 */
function leftText(leftMs: number, urgent: boolean): string {
  if (leftMs <= 0) return "已到期";
  if (leftMs < HOUR) return "不到 1 小时到期";
  return urgent ? `还有 ${Math.floor(leftMs / HOUR)} 小时到期` : `还有 ${Math.floor(leftMs / DAY)} 天到期`;
}

/**
 * 到期日旁边的提示：剩 7 天以内出现，剩 1 天以内换成更醒目的样式。
 * 回放时不显示：那时页面的时钟是历史时刻，算出来的剩余时间是错的（到期日本身照常显示）。
 */
export function ExpiryNotice({ expiresAtMs }: { readonly expiresAtMs: number }) {
  const replaying = useReplaying();
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const { noticeMs, urgentMs } = APP_CONFIG.subscription;
  const leftMs = expiresAtMs - nowMs;
  if (replaying || leftMs > noticeMs) return null;
  const urgent = leftMs <= urgentMs;
  return (
    <dd>
      <span
        className={`ptag ptag--${urgent ? "bad" : "delayed"}`}
        role={urgent ? "alert" : "status"}
        title="到期后会自动退出登录"
      >
        {leftText(leftMs, urgent)}
      </span>
    </dd>
  );
}
