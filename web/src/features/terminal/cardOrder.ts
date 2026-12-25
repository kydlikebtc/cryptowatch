import { z } from "zod";

import { usePersistedState } from "../../app/usePersistedState.ts";

/** 终端页两张大图谁在前。默认全景图在上、梯度图在下；打开后互换位置，只记在这个浏览器里。 */
export const LADDER_FIRST_KEY = "cd.terminal.ladder_first.v1";
const LadderFirstSchema = z.boolean();

export interface CardOrder {
  readonly ladderFirst: boolean;
  readonly toggle: () => void;
}

export function useCardOrder(): CardOrder {
  const [ladderFirst, setLadderFirst] = usePersistedState(LADDER_FIRST_KEY, LadderFirstSchema, false);
  return {
    ladderFirst,
    toggle: () => {
      setLadderFirst((current) => !current);
    },
  };
}
