/** 端到端本地栈使用的端口；可用环境变量覆盖，避免与本机其它服务冲突。 */
const DEFAULT_PUBLIC_PORT = 18080;
const DEFAULT_INGEST_PORT = 18081;

export interface E2ePorts {
  readonly publicPort: number;
  readonly ingestPort: number;
}

function readPort(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw === "") return fallback;
  const port = Number(raw);
  if (!Number.isInteger(port) || port < 1 || port > 65_535) {
    throw new Error(`${name} 不是合法端口: ${raw}`);
  }
  return port;
}

export function e2ePorts(): E2ePorts {
  return {
    publicPort: readPort("E2E_PUBLIC_PORT", DEFAULT_PUBLIC_PORT),
    ingestPort: readPort("E2E_INGEST_PORT", DEFAULT_INGEST_PORT),
  };
}
