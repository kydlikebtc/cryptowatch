import { tmpdir } from "node:os";
import path from "node:path";

/** 性能测量的运行参数；全部可用环境变量覆盖。 */
export interface PerfEnv {
  /** 预览服务端口，只监听回环地址。 */
  readonly port: number;
  /** 构建产物与测量结果的目录，默认在系统临时目录，不进仓库。 */
  readonly workDir: string;
  /** 用本机已装的浏览器（如 chrome）；不设则用 Playwright 自带的 Chromium。 */
  readonly channel: string | undefined;
}

const DEFAULT_PORT = 19_072;

export function readPerfEnv(env: Readonly<Record<string, string | undefined>>): PerfEnv {
  const port = Number(env["PANO_PERF_PORT"] ?? DEFAULT_PORT);
  if (!Number.isInteger(port) || port < 1 || port > 65_535) {
    throw new Error(`PANO_PERF_PORT 不是合法端口: ${env["PANO_PERF_PORT"] ?? ""}`);
  }
  return {
    port,
    workDir: env["PANO_PERF_DIR"] ?? path.join(tmpdir(), "panorama-perf"),
    channel: env["E2E_BROWSER_CHANNEL"],
  };
}
