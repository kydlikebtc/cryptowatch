import { execFile } from "node:child_process";
import path from "node:path";
import { promisify } from "node:util";

import { e2ePorts } from "./ports.ts";
import type { E2ePorts } from "./ports.ts";
import { FIXTURES_DIR, REPO_ROOT, startStack } from "./stack.ts";
import type { Stack, StackEnv } from "./stack.ts";

/**
 * 链上用例自己的一套本地中继：共用栈里没有链上服务的块（终端页既有用例按「只有行情侧」断言），
 * 在那里推链上块会改变它们看到的条数，所以这里另起一套，端口取共用栈的端口加 PORT_OFFSET。
 */
const execFileAsync = promisify(execFile);

const PORT_OFFSET = 10;

function chainPorts(): E2ePorts {
  const shared = e2ePorts();
  return { publicPort: shared.publicPort + PORT_OFFSET, ingestPort: shared.ingestPort + PORT_OFFSET };
}

/** 这套中继的页面地址；用例文件用它覆盖 baseURL。 */
export function chainBaseUrl(): string {
  return `http://127.0.0.1:${chainPorts().publicPort}`;
}

/** 起一套独立的中继并灌好行情侧的块；链上侧的块由用例自己推。 */
export async function startChainStack(): Promise<Stack> {
  const ports = chainPorts();
  const before = { E2E_PUBLIC_PORT: process.env["E2E_PUBLIC_PORT"], E2E_INGEST_PORT: process.env["E2E_INGEST_PORT"] };
  // startStack 从环境变量读端口：借用它的这一小段时间里换成自己的，之后还原，不影响共用栈。
  process.env["E2E_PUBLIC_PORT"] = String(ports.publicPort);
  process.env["E2E_INGEST_PORT"] = String(ports.ingestPort);
  try {
    return await startStack();
  } finally {
    for (const [key, value] of Object.entries(before)) {
      if (value === undefined) Reflect.deleteProperty(process.env, key);
      else process.env[key] = value;
    }
  }
}

export interface ChainReplayOptions {
  /** 把生成时刻设为多少秒之前，用来构造「数据延迟 / 过期」。 */
  readonly ageS?: number;
  /** 不平移样例里的时刻：哨兵事件的 id 不变，页面才分得清哪一条是新来的。 */
  readonly keepTimes?: boolean;
  /** 改用别的夹具目录；缺省是仓库里的契约样例。 */
  readonly fixturesDir?: string;
}

/** 回放链上服务的六个块（`python -m chain replay`，不连任何数据源）。 */
export async function replayChain(env: StackEnv, options: ChainReplayOptions = {}): Promise<void> {
  const { ageS = 0, keepTimes = false, fixturesDir = FIXTURES_DIR } = options;
  const python = process.env["E2E_PYTHON"] ?? path.join(REPO_ROOT, ".venv", "bin", "python");
  await execFileAsync(
    python,
    [
      "-m", "chain", "replay", "--fixtures", fixturesDir, "--age-s", String(ageS),
      ...(keepTimes ? ["--keep-times"] : []),
    ],
    { cwd: REPO_ROOT, env },
  );
}
