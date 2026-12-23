import { useCallback, useState } from "react";

import { createLogger } from "../../../src/lib/logger.ts";
import { describeError } from "../api/messages.ts";

const log = createLogger("admin.action");

export interface ActionNotice {
  readonly tone: "ok" | "error";
  readonly text: string;
}

export interface Action {
  readonly busy: boolean;
  readonly notice: ActionNotice | null;
  /** 执行一个改动类操作；`task` 返回成功后的提示。结果是否成功由返回值给出，不抛异常。 */
  readonly run: (task: () => Promise<string>) => Promise<boolean>;
}

export function useAction(): Action {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<ActionNotice | null>(null);
  const run = useCallback(async (task: () => Promise<string>): Promise<boolean> => {
    setBusy(true);
    setNotice(null);
    try {
      setNotice({ tone: "ok", text: await task() });
      return true;
    } catch (error) {
      log.warn("failed", { error });
      setNotice({ tone: "error", text: describeError(error) });
      return false;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, notice, run };
}
