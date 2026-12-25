import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { cp, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";

import { FIXTURES_DIR, REPO_ROOT, pythonBin, replayFixtures } from "./stack.ts";
import type { StackEnv } from "./stack.ts";

/** 造一轮新的妖币扫描（不是用例文件）。 */
const execFileAsync = promisify(execFile);

/**
 * 在妖币块样例的信号清单最前面加一条「这一轮刚进入某阶段」，其余原样保留；用契约包重新封好（重算内容哈希）。
 * 样例里原有的信号都早于这一轮，回放把时刻一起平移之后，只有加进去的这条是新的。
 */
const STAGE_CHANGE_SCRIPT = `
import sys
from pathlib import Path

from contract import build_envelope, dump_envelope, parse_envelope

path = Path(sys.argv[1]) / "squeeze.envelope.json"
envelope = parse_envelope("squeeze", path.read_bytes())
payload = envelope.payload
entered = payload.signals[0].model_copy(
    update={
        "id": f"e2e-{sys.argv[2]}",
        "sym": sys.argv[2],
        "prev_stage_code": "STEALTH",
        "stage_code": "IGNITE",
        "triggered_ms": payload.run.started_ms,
    }
)
sealed = build_envelope(
    "squeeze",
    payload.model_copy(update={"signals": (entered, *payload.signals)}),
    generated_ms=envelope.generated_ms,
    cadence_s=envelope.cadence_s,
)
path.write_bytes(dump_envelope(sealed))
`;

interface StageNames {
  readonly payload: { readonly rules: { readonly stages: readonly { readonly code: string; readonly label: string }[] } };
}

/** 点火阶段的中文名：由服务端规则下发，从样例里取，不在用例里手抄。 */
export function igniteLabel(): string {
  const sample = JSON.parse(readFileSync(path.join(FIXTURES_DIR, "squeeze.envelope.json"), "utf8")) as StageNames;
  const label = sample.payload.rules.stages.find((stage) => stage.code === "IGNITE")?.label;
  if (label === undefined) throw new Error("样例的规则里没有点火阶段");
  return label;
}

/** 发布新的一轮：`sym` 刚从潜伏进入点火。 */
export async function publishIgnition(env: StackEnv, sym: string): Promise<void> {
  const dir = await mkdtemp(path.join(tmpdir(), "crypto-desk-e2e-squeeze-"));
  try {
    await cp(FIXTURES_DIR, dir, { recursive: true });
    await execFileAsync(pythonBin(), ["-c", STAGE_CHANGE_SCRIPT, dir, sym], { cwd: REPO_ROOT, env });
    await replayFixtures(env, 0, dir);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}
