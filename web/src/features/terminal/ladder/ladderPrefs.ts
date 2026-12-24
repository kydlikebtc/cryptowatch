import { z } from "zod";

import { APP_CONFIG } from "../../../config.ts";

/** 梯度图的筛选存在本机，下次打开保持上次的选择。结构变了就换键名。 */
export const PREFS_KEY = "cd.ladder.v1";

export const PrefsSchema = z.object({
  /** 关掉的类别 id。 */
  off: z.array(z.string()).max(APP_CONFIG.terminal.ladder.savedOffMax),
  showAll: z.boolean(),
});
export type LadderPrefs = z.infer<typeof PrefsSchema>;

export const NO_FILTER: LadderPrefs = { off: [], showAll: false };

/** 点一下类别开关：关着的打开，开着的关掉。 */
export function toggledOff(off: readonly string[], id: string): string[] {
  return off.includes(id) ? off.filter((item) => item !== id) : [...off, id];
}
