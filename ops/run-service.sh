#!/usr/bin/env bash
# launchd 用它起一个常驻服务（安装见 ops/services.py，命令是 `make services-install`）：
#   ops/run-service.sh relay|market|chain|squeeze
# 从仓库根的 .env.dev 读配置，日志接着写到 data/<服务>.log。最后换成服务进程本身，停止信号与退出码都直接归它。
# 退出码：服务自己的退出码；2 = 用法不对或缺 .env.dev。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

readonly NAME="${1:-}"
case "${NAME}" in
  relay) MODE=serve ;;
  market | chain | squeeze) MODE=run ;;
  *)
    printf '用法：ops/run-service.sh relay|market|chain|squeeze\n' >&2
    exit 2
    ;;
esac

log() {
  # log <级别> <事件> <附加字段>：与服务自己的日志同一种格式，一行一个 JSON。
  printf '{"ts":"%s","level":"%s","service":"%s","logger":"ops.run_service","event":"%s",%s}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "${NAME}" "$2" "$3"
}

mkdir -p data
exec >>"data/${NAME}.log" 2>&1

if [ ! -r .env.dev ]; then
  log error service_env_missing '"hint":"make setup"'
  exit 2
fi
set -a
# shellcheck source=/dev/null
. ./.env.dev
set +a

if [ "${NAME}" = relay ]; then
  # 不填就只听本机：中继自己的默认是对外监听，那是给前面有反向代理的部署用的。
  export RELAY_PUBLIC_HOST="${RELAY_PUBLIC_HOST:-127.0.0.1}"
  # 构建过的页面由中继提供；没构建的不设，设了中继会拒绝启动。
  if [ -f web/dist/index.html ]; then export RELAY_STATIC_DIR="${RELAY_STATIC_DIR:-web/dist}"; fi
  if [ -f web/dist-admin/index.html ]; then export RELAY_ADMIN_STATIC_DIR="${RELAY_ADMIN_STATIC_DIR:-web/dist-admin}"; fi
fi

# 记下起的是哪一版代码：自动拉起时用的是当时工作区里的代码，排查时要对得上。
log info service_launch "\"mode\":\"${MODE}\",\"rev\":\"$(git rev-parse --short HEAD 2>/dev/null || printf unknown)\",\"pid\":$$"
exec .venv/bin/python -m "${NAME}" "${MODE}"
