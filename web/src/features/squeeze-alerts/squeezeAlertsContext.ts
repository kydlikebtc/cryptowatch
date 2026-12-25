import { createContext, use } from "react";

import type { StageCode } from "../../contract/index.ts";
import type { SqueezeAlertSettings, WatchReject } from "./squeezeAlertSettings.ts";

export interface SqueezeAlertsApi {
  readonly settings: SqueezeAlertSettings;
  /** 设置存进了浏览器；为 false 时关掉页面就没了。 */
  readonly saved: boolean;
  /** 现在不能改的原因（历史回放，可直接展示）；正常为 null。 */
  readonly locked: string | null;
  readonly setOn: (on: boolean) => void;
  readonly toggleStage: (code: StageCode) => void;
  /** 加一个关注的标的；加上了返回 null。 */
  readonly watch: (raw: string) => WatchReject | null;
  readonly unwatch: (sym: string) => void;
}

export const SqueezeAlertsContext = createContext<SqueezeAlertsApi | null>(null);

export function useSqueezeAlerts(): SqueezeAlertsApi {
  const api = use(SqueezeAlertsContext);
  if (!api) throw new Error("useSqueezeAlerts 必须在 SqueezeAlertsProvider 内使用");
  return api;
}
