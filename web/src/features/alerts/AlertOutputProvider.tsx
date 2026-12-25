import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { createLogger } from "../../lib/logger.ts";
import { AlertOutputContext } from "./alertOutputContext.ts";
import type { AlertOutputApi, AlertRequest, AlertResult } from "./alertOutputContext.ts";
import { useNotifySwitch, useSoundSwitch } from "./useAlertSwitches.ts";
import type { AlertMessage, NotifySwitch, SoundSwitch } from "./useAlertSwitches.ts";

const log = createLogger("alerts.output");

interface Outlets {
  readonly sound: SoundSwitch;
  readonly notify: NotifySwitch;
}

/**
 * 按两个开关当下的状态把一次请求送出去。通知看的是偏好（wanted），不看上次渲染时算好的 on：
 * 权限可能刚被收回或刚在别的标签页重新给了，能不能弹由 show 当场判断，弹不出再关开关并说明。
 */
function deliver({ sound, notify }: Outlets, request: AlertRequest, onNotifyFailed: () => void): AlertResult {
  const played = request.sound && sound.on && sound.play();
  const planned = notify.wanted ? request.notifications.length : 0;
  const shown = notify.wanted ? request.notifications.filter((note) => notify.show(note, onNotifyFailed)).length : 0;
  log.info("alert.emit", {
    soundWanted: request.sound,
    soundOn: sound.on,
    soundBlocked: sound.blocked,
    notifyOn: notify.on,
    notifyWanted: notify.wanted,
    played,
    planned,
    shown,
  });
  if (planned > 0 && shown === 0) notify.fail();
  return { played, shown };
}

/**
 * 提示音与系统通知的唯一出口，见 AlertOutputApi。放在应用外壳外面、每个登录后的页面都在它里面：
 * 切页面不会重建音频、不会丢掉已经解锁的状态，单张卡片出错也影响不到它。
 */
export function AlertOutputProvider({ children }: { readonly children: ReactNode }) {
  const [message, setMessage] = useState<AlertMessage | null>(null);
  const sound = useSoundSwitch(setMessage);
  const notify = useNotifySwitch(setMessage);
  // 触发提醒的人（订阅回调、定时器）不跟着渲染走，这里让它们随时拿到最新的开关状态。
  const outlets = useRef<Outlets>({ sound, notify });
  useEffect(() => {
    outlets.current = { sound, notify };
  });
  const emit = useCallback<AlertOutputApi["emit"]>(
    (request) =>
      deliver(outlets.current, request, () => {
        outlets.current.notify.fail();
      }),
    [],
  );
  const clearMessage = useCallback(() => {
    setMessage(null);
  }, []);
  return (
    <AlertOutputContext
      value={{
        sound: { on: sound.on, toggle: sound.toggle },
        notify: { on: notify.on, toggle: notify.toggle },
        message: message?.full ?? null,
        messageBrief: message?.brief ?? null,
        clearMessage,
        soundBlocked: sound.blocked,
        emit,
      }}
    >
      {children}
    </AlertOutputContext>
  );
}
