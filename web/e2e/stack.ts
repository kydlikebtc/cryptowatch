import { execFile, spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, openSync, closeSync, readFileSync } from "node:fs";
import { cp, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";

import { e2ePorts } from "./ports.ts";
import type { E2ePorts } from "./ports.ts";

/**
 * 端到端用的本地栈：真实的中继进程（托管 web/dist）+ 管理 CLI 现场发码 + 夹具回放
 * （`squeeze replay` 灌 P0 的两个块，`market replay` 灌终端页的九个块与实时价）。
 * 数据（各服务的 SQLite、块归档、块文件、日志）都在系统临时目录，结束时整目录删除；
 * 密钥与订阅码在启动时随机生成，只存在于进程环境变量里，不落盘到仓库。
 */
const execFileAsync = promisify(execFile);

export const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
export const FIXTURES_DIR = path.join(REPO_ROOT, "tests", "fixtures", "contract");
const DIST_DIR = path.join(REPO_ROOT, "web", "dist");
const CADDYFILE = path.join(REPO_ROOT, "ops", "Caddyfile");

const SECRET_BYTES = 32;
const CODE_DEVICES = 3;
const CODE_DAYS = 1;
const HEALTH_TIMEOUT_MS = 20_000;
const HEALTH_POLL_MS = 200;
const STOP_TIMEOUT_MS = 5_000;
const LOG_TAIL_CHARS = 4_000;
/** globalSetup 灌夹具时顺带推的实时价条数（让 /api/price 一开始就有值）。 */
const SEED_PRICES = 2;
/** 加快会话活跃刷新与 SSE 心跳，让「最久未活跃」在几秒内可区分。 */
const FAST_SECONDS = "1";

export const ENV_KEYS = {
  code: "E2E_CODE",
  stackEnv: "E2E_STACK_ENV",
} as const;

export type StackEnv = Readonly<Record<string, string>>;

export interface Stack {
  readonly code: string;
  readonly env: StackEnv;
  readonly stop: () => Promise<void>;
}

export function pythonBin(): string {
  const bin = process.env["E2E_PYTHON"] ?? path.join(REPO_ROOT, ".venv", "bin", "python");
  if (!existsSync(bin)) {
    throw new Error(`找不到 Python 解释器 ${bin}：先在仓库根执行 uv sync（或设 E2E_PYTHON）`);
  }
  return bin;
}

/** 用生产 Caddyfile 里的 CSP 跑测试，顺带验证构建产物与它兼容。 */
function productionCsp(): string {
  const match = /\?Content-Security-Policy "([^"]+)"/.exec(readFileSync(CADDYFILE, "utf8"));
  if (!match?.[1]) throw new Error(`在 ${CADDYFILE} 里找不到 Content-Security-Policy`);
  return match[1];
}

function buildEnv(workDir: string, { publicPort, ingestPort }: E2ePorts): StackEnv {
  const inherited = Object.fromEntries(
    Object.entries(process.env).filter(
      (entry): entry is [string, string] =>
        entry[1] !== undefined && !/^(RELAY_|SQUEEZE_|MARKET_)/.test(entry[0]),
    ),
  );
  return {
    ...inherited,
    RELAY_CODE_PEPPER: randomBytes(SECRET_BYTES).toString("hex"),
    RELAY_INGEST_SECRET: randomBytes(SECRET_BYTES).toString("hex"),
    RELAY_CODE_PREFIX: "E2E",
    RELAY_DB_URL: `sqlite:///${path.join(workDir, "relay.db")}`,
    RELAY_DATA_DIR: path.join(workDir, "relay"),
    // 不设的话块归档会写到仓库的 data/ 下。
    RELAY_ARCHIVE_DB_URL: `sqlite:///${path.join(workDir, "relay_archive.db")}`,
    RELAY_STATIC_DIR: DIST_DIR,
    RELAY_COOKIE_SECURE: "false",
    RELAY_EVICTION_POLICY: "least_recently_active",
    RELAY_PUBLIC_HOST: "127.0.0.1",
    RELAY_PUBLIC_PORT: String(publicPort),
    RELAY_INGEST_HOST: "127.0.0.1",
    RELAY_INGEST_PORT: String(ingestPort),
    RELAY_LAST_SEEN_THROTTLE_S: FAST_SECONDS,
    RELAY_SSE_PING_S: FAST_SECONDS,
    RELAY_LOGIN_IP_LIMIT: "100",
    RELAY_CSP: productionCsp(),
    SQUEEZE_DB_URL: `sqlite:///${path.join(workDir, "squeeze.db")}`,
    MARKET_DB_URL: `sqlite:///${path.join(workDir, "market.db")}`,
    RELAY_INGEST_URL: `http://127.0.0.1:${ingestPort}`,
  };
}

function tail(file: string): string {
  try {
    return readFileSync(file, "utf8").slice(-LOG_TAIL_CHARS);
  } catch {
    return "（读不到日志）";
  }
}

async function waitForHealth(baseUrl: string, relay: ChildProcess, logFile: string): Promise<void> {
  const deadline = Date.now() + HEALTH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (relay.exitCode !== null) {
      throw new Error(`中继启动失败（退出码 ${relay.exitCode}）:\n${tail(logFile)}`);
    }
    try {
      const response = await fetch(`${baseUrl}/healthz`);
      if (response.ok) return;
    } catch {
      // 还没开始监听，继续等
    }
    await new Promise((resolve) => setTimeout(resolve, HEALTH_POLL_MS));
  }
  throw new Error(`中继在 ${HEALTH_TIMEOUT_MS}ms 内没有就绪:\n${tail(logFile)}`);
}

async function stopProcess(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return;
  const exited = new Promise<void>((resolve) => {
    child.once("exit", () => {
      resolve();
    });
  });
  child.kill("SIGINT");
  const timer = setTimeout(() => child.kill("SIGKILL"), STOP_TIMEOUT_MS);
  await exited;
  clearTimeout(timer);
}

/** 运行中继管理 CLI，返回标准输出。 */
export async function relayAdmin(env: StackEnv, args: readonly string[]): Promise<string> {
  const { stdout } = await execFileAsync(pythonBin(), ["-m", "relay", "admin", ...args], {
    cwd: REPO_ROOT,
    env,
  });
  return stdout;
}

async function createCode(env: StackEnv): Promise<string> {
  const stdout = await relayAdmin(env, [
    "codes", "create", "--label", "端到端", "--days", String(CODE_DAYS), "--devices", String(CODE_DEVICES),
  ]);
  const code = stdout.trim();
  if (!/^E2E-[A-Z0-9]{4}-[A-Z0-9]{4}$/.test(code)) throw new Error("管理 CLI 没有输出合法的订阅码");
  return code;
}

/** 当前全部会话的 id（管理 CLI 的 `sessions list --json` 每行一个 JSON 对象）。 */
export async function listSessionIds(env: StackEnv): Promise<readonly number[]> {
  const stdout = await relayAdmin(env, ["sessions", "list", "--json"]);
  return stdout
    .split("\n")
    .filter((line) => line.trim() !== "")
    .map((line) => (JSON.parse(line) as { id: number }).id);
}

/** 回放夹具并发布到本地中继；`ageS` > 0 时把生成时刻倒退，用来构造「数据延迟 / 过期」。缺省用仓库里的契约样例。 */
export async function replayFixtures(env: StackEnv, ageS = 0, fixturesDir = FIXTURES_DIR): Promise<void> {
  await execFileAsync(
    pythonBin(),
    ["-m", "squeeze", "replay", "--fixtures", fixturesDir, "--age-s", String(ageS)],
    { cwd: REPO_ROOT, env },
  );
}

export interface MarketReplayOptions {
  /** 把块的生成时刻与价格时刻倒退多少秒（构造「数据延迟 / 过期」）。 */
  readonly ageS?: number;
  /** 推多少条实时价；0 表示只发块。 */
  readonly prices?: number;
  /** 相邻两条价格的间隔，秒。 */
  readonly priceIntervalS?: number;
  /**
   * 不平移样例里的时刻。哨兵事件的 id 由时刻算出：时刻不动，id 才不变，
   * 页面才分得清「哪一条是新来的」（默认每次回放都会把全部事件平移到当前时刻）。
   */
  readonly keepTimes?: boolean;
  /** 改用别的夹具目录；缺省是仓库里的契约样例。 */
  readonly fixturesDir?: string;
}

/**
 * 回放终端页的九个块与一串实时价（`python -m market replay`，不连交易所）。
 * 返回的 Promise 在全部价格推完后才结束；想边推边断言就不要 await 它。
 */
export async function replayMarket(env: StackEnv, options: MarketReplayOptions = {}): Promise<void> {
  const { ageS = 0, prices = 0, priceIntervalS = 1, keepTimes = false, fixturesDir = FIXTURES_DIR } = options;
  await execFileAsync(
    pythonBin(),
    [
      "-m", "market", "replay", "--fixtures", fixturesDir,
      "--age-s", String(ageS), "--prices", String(prices), "--price-interval-s", String(priceIntervalS),
      ...(keepTimes ? ["--keep-times"] : []),
    ],
    { cwd: REPO_ROOT, env },
  );
}

/**
 * 在某个哨兵块的样例最前面加一条新事件，其余事件原样保留；信封用契约包重新封好（重算内容哈希）。
 * 第三个参数决定新事件的时刻：`now` = 此刻（刚发生的事件，页面会高亮）；`stale` = 比样例里最新的一条
 * 晚一分钟（样例时刻早已过去：模拟重启补算带出来的历史事件，页面只列出、不当作新事件）。
 */
const EXTRA_SENTINEL_SCRIPT = `
import sys
import time
from pathlib import Path

from contract import (
    MAX_BLOCK_EVENTS,
    MAX_IMPORTANT_EVENTS,
    build_envelope,
    dump_envelope,
    is_important,
    parse_envelope,
    sentinel_event_id,
)

block = sys.argv[4]
path = Path(sys.argv[1]) / f"{block}.envelope.json"
envelope = parse_envelope(block, path.read_bytes())
events = envelope.payload.events
ts_ms = events[0].ts_ms + 60_000
if sys.argv[3] == "now":
    ts_ms = max(ts_ms, int(time.time() * 1000))
dedup_key = f"e2e_extra:{ts_ms}"
extra = events[0].model_copy(
    update={
        "id": sentinel_event_id(dedup_key, ts_ms),
        "ts_ms": ts_ms,
        "dedup_key": dedup_key,
        "title": sys.argv[2],
    }
)
# 与发布方一致：events 只留最近的若干条，达到重要严重度的另记一份。
update = {"events": (extra, *events)[:MAX_BLOCK_EVENTS]}
if is_important(extra):
    important = envelope.payload.important
    update["important"] = (extra, *important)[:MAX_IMPORTANT_EVENTS]
    update["important_n_24h"] = (envelope.payload.important_n_24h or 0) + 1
payload = envelope.payload.model_copy(update=update)
sealed = build_envelope(
    block, payload, generated_ms=envelope.generated_ms, cadence_s=envelope.cadence_s
)
path.write_bytes(dump_envelope(sealed))
`;

export interface TempFixtures {
  readonly dir: string;
  readonly remove: () => Promise<void>;
}

/** 新增事件的时刻：`now` 是此刻刚发生，`stale` 是样例时刻（早已过去）。 */
export type ExtraEventWhen = "now" | "stale";
/** 新增事件放进哪个块：行情侧或链上侧。 */
export type SentinelFixtureBlock = "sentinels" | "chain_sentinels";

/** 复制一份夹具到临时目录，并让其中的哨兵块多出一条标题为 `title` 的新事件；用完调 `remove`。 */
export async function fixturesWithExtraSentinel(
  env: StackEnv,
  title: string,
  when: ExtraEventWhen = "now",
  block: SentinelFixtureBlock = "sentinels",
): Promise<TempFixtures> {
  const dir = await mkdtemp(path.join(tmpdir(), "crypto-desk-e2e-fixtures-"));
  const remove = (): Promise<void> => rm(dir, { recursive: true, force: true });
  try {
    await cp(FIXTURES_DIR, dir, { recursive: true });
    await execFileAsync(pythonBin(), ["-c", EXTRA_SENTINEL_SCRIPT, dir, title, when, block], { cwd: REPO_ROOT, env });
  } catch (error) {
    await remove();
    throw error;
  }
  return { dir, remove };
}

/** 推一条指定价格的实时价（顺带把各块按样例原样重发一遍，内容不变）。 */
export async function pushPrice(env: StackEnv, price: number): Promise<void> {
  const dir = await mkdtemp(path.join(tmpdir(), "crypto-desk-e2e-price-"));
  try {
    await cp(FIXTURES_DIR, dir, { recursive: true });
    const file = path.join(dir, "price.tick.json");
    const tick = JSON.parse(await readFile(file, "utf8")) as Record<string, unknown>;
    await writeFile(file, JSON.stringify({ ...tick, price }));
    await replayMarket(env, { keepTimes: true, prices: 1, fixturesDir: dir });
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

/** 起一套本地栈；`ports` 让个别用例文件另起一套自己的，不影响共用的那套。 */
export async function startStack(ports: E2ePorts = e2ePorts()): Promise<Stack> {
  if (!existsSync(path.join(DIST_DIR, "index.html"))) {
    throw new Error("找不到 web/dist/index.html：先执行 pnpm build（make e2e 会自动构建）");
  }
  const workDir = await mkdtemp(path.join(tmpdir(), "crypto-desk-e2e-"));
  const env = buildEnv(workDir, ports);
  const logFile = path.join(workDir, "relay.log");
  const logFd = openSync(logFile, "a");
  const relay = spawn(pythonBin(), ["-m", "relay", "serve"], {
    cwd: REPO_ROOT,
    env,
    stdio: ["ignore", logFd, logFd],
  });
  closeSync(logFd);
  const stop = async (): Promise<void> => {
    await stopProcess(relay);
    await rm(workDir, { recursive: true, force: true });
  };
  try {
    await waitForHealth(`http://127.0.0.1:${env["RELAY_PUBLIC_PORT"] ?? ""}`, relay, logFile);
    const code = await createCode(env);
    await replayFixtures(env);
    await replayMarket(env, { prices: SEED_PRICES });
    return { code, env, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

/** 测试进程里读取 globalSetup 放进环境变量的订阅码与栈环境。 */
export function stackFromEnv(): { readonly code: string; readonly env: StackEnv } {
  const code = process.env[ENV_KEYS.code];
  const rawEnv = process.env[ENV_KEYS.stackEnv];
  if (!code || !rawEnv) throw new Error("本地栈没有启动：端到端测试必须经 playwright 的 globalSetup 运行");
  return { code, env: JSON.parse(rawEnv) as StackEnv };
}
