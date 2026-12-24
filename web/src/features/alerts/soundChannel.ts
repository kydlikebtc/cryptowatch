import type { ReadableStore } from "../../lib/store.ts";
import { createTabLock } from "../../lib/tabLock.ts";
import { createBeeper } from "./browserAlerts.ts";
import type { BeepConfig, SoundState } from "./browserAlerts.ts";

/**
 * 提示音 + 标签页锁：开着几个标签页时，同一声提示只有一个响。
 * 只有「开关开着而且真的能出声」的标签页才去排队：没点过页面、出不了声的标签页
 * 要是占着位子，结果就是谁都不响。
 */
export interface SoundChannel {
  readonly state: ReadableStore<SoundState>;
  /** 开关状态（回放中视为关）。 */
  readonly setOn: (on: boolean) => void;
  /** 在用户手势里调用，见 Beeper.unlock。 */
  readonly unlock: (sample: boolean) => boolean;
  /** 响一声；出不了声、或该由别的标签页响时返回 false。 */
  readonly play: () => boolean;
  readonly close: () => void;
}

export function createSoundChannel(config: BeepConfig, lockName: string): SoundChannel {
  const beeper = createBeeper(config);
  const lock = createTabLock(lockName);
  let on = false;
  const settle = (): void => {
    if (on && beeper.state.getState() === "ready") lock.acquire();
    else lock.release();
  };
  beeper.state.subscribe(settle);
  return {
    state: beeper.state,
    setOn: (next) => {
      on = next;
      settle();
    },
    unlock: beeper.unlock,
    play: () => on && lock.held() && beeper.play(),
    close: () => {
      on = false;
      lock.release();
      beeper.close();
    },
  };
}
