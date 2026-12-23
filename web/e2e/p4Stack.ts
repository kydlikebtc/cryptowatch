import { execFile } from "node:child_process";
import path from "node:path";
import { promisify } from "node:util";

import { e2ePorts } from "./ports.ts";
import type { E2ePorts } from "./ports.ts";
import { FIXTURES_DIR, REPO_ROOT, pythonBin, startStack } from "./stack.ts";
import type { Stack, StackEnv } from "./stack.ts";

/**
 * P4 用例自己的一套本地中继，端口 = 共用栈的端口加 PORT_OFFSET：
 * - 共用栈里没有 P4 的块（等于计算节点还没升级），既有用例按那个样子断言，这里不去改变它；
 * - 回放用例要自己安排归档里有哪几个时刻的快照，不能混进别的用例推的数据。
 */
const execFileAsync = promisify(execFile);
const PORT_OFFSET = 20;
const PUBLISH_SCRIPT = path.join(import.meta.dirname, "publish_p4.py");

function p4Ports(): E2ePorts {
  const shared = e2ePorts();
  return { publicPort: shared.publicPort + PORT_OFFSET, ingestPort: shared.ingestPort + PORT_OFFSET };
}

/** 这套中继的页面地址；用例文件用它覆盖 baseURL。 */
export function p4BaseUrl(): string {
  return `http://127.0.0.1:${p4Ports().publicPort}`;
}

/** 起一套独立的中继，灌好行情侧的九个块；P4 的块由用例自己推。 */
export function startP4Stack(): Promise<Stack> {
  return startStack(p4Ports());
}

export interface P4PublishOptions {
  /** 把生成时刻设为多少秒之前（归档按生成时刻存放）。 */
  readonly ageS?: number;
  /** 线上分数正负对调，用来认出页面上是哪一份。 */
  readonly mirrorScore?: boolean;
}

/** 发布评分、哨兵体检，以及疑似拐点与宏观的可用态（`publish_p4.py`，不连任何数据源）。 */
export async function publishP4(env: StackEnv, options: P4PublishOptions = {}): Promise<void> {
  const { ageS = 0, mirrorScore = false } = options;
  await execFileAsync(
    pythonBin(),
    [PUBLISH_SCRIPT, FIXTURES_DIR, "--age-s", String(ageS), ...(mirrorScore ? ["--mirror-score"] : [])],
    { cwd: REPO_ROOT, env },
  );
}
