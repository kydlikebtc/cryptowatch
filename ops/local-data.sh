#!/usr/bin/env bash
# 本机（不用 Docker 部署）的备份与恢复：按仓库根的 .env.dev 找到各个库，交给同目录的 backup.sh / restore.sh。
#   ops/local-data.sh backup [名字]              备份到当天的目录；给了名字就另存一份，不参与轮转
#   ops/local-data.sh restore                    列出有哪些备份，不改任何东西
#   ops/local-data.sh restore <备份> [库名…]     恢复；要先停服务（make services-stop）
# 装了自动运行的 Mac 每天 04:30 由 launchd 跑一次 backup（见 ops/services.py）。
#
# 可以写进 .env.dev 的变量（含义见 backup.sh 开头），不写时用：
#   BACKUP_DIR=data/backup  BACKUP_KEEP_DAYS=7  BACKUP_SQLITE_TIMEOUT_MS=30000
#   BACKUP_STATUS_PATH=<RELAY_DATA_DIR>/backup.status.json
# 退出码与 backup.sh / restore.sh 相同；用法不对、没有 .env.dev、库地址认不出来都是 2。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

die() {
  printf '%s\n' "$1" >&2
  exit 2
}

db_path() {
  # db_path <变量名> <默认地址>：把 sqlite:///data/x.db 换成文件路径。值里可能有别的库的口令，报错时不打印。
  local url="${!1:-$2}"
  case "${url}" in
    sqlite:///?*) printf '%s' "${url#sqlite:///}" ;;
    *) die "$1 不是 sqlite:/// 开头的文件地址，备份不了" ;;
  esac
}

case "${1:-}" in
  backup | restore) ;;
  *) die "用法：ops/local-data.sh backup [名字] | restore [备份 [库名…]]" ;;
esac
readonly ACTION="$1"
shift
[ -r .env.dev ] || die "没有 .env.dev，先跑一次 make setup"
# 不整份导出：里面还有写入密钥与推送令牌，备份用不着。
# shellcheck source=/dev/null
. ./.env.dev

RELAY_DB_PATH="$(db_path RELAY_DB_URL sqlite:///data/relay.db)"
SQUEEZE_DB_PATH="$(db_path SQUEEZE_DB_URL sqlite:///data/squeeze.db)"
MARKET_DB_PATH="$(db_path MARKET_DB_URL sqlite:///data/market.db)"
CHAIN_DB_PATH="$(db_path CHAIN_DB_URL sqlite:///data/chain.db)"
RELAY_ARCHIVE_DB_PATH="$(db_path RELAY_ARCHIVE_DB_URL sqlite:///data/relay_archive.db)"
MARKET_RAW_DB_PATH="$(db_path MARKET_RAW_ARCHIVE_DB_URL sqlite:///data/market_raw.db)"
# 没设时中继自己用的就是 data，不是模板里填的 data/relay。
readonly RELAY_FOLDER="${RELAY_DATA_DIR:-data}"
RELAY_BLOCKS_DIR="${RELAY_FOLDER}/blocks"
BACKUP_DIR="${BACKUP_DIR:-data/backup}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"
BACKUP_SQLITE_TIMEOUT_MS="${BACKUP_SQLITE_TIMEOUT_MS:-30000}"
BACKUP_STATUS_PATH="${BACKUP_STATUS_PATH:-${RELAY_FOLDER}/backup.status.json}"
export RELAY_DB_PATH SQUEEZE_DB_PATH MARKET_DB_PATH CHAIN_DB_PATH RELAY_ARCHIVE_DB_PATH MARKET_RAW_DB_PATH
export RELAY_BLOCKS_DIR BACKUP_DIR BACKUP_KEEP_DAYS BACKUP_SQLITE_TIMEOUT_MS BACKUP_STATUS_PATH
export BACKUP_ARCHIVE BACKUP_MARKET_RAW BACKUP_AFTER_COMMAND BACKUP_AFTER_TIMEOUT_S RELAY_CODE_PEPPER
# 出错时给的命令按本机的写，不套 docker compose。
export BACKUP_LOCAL=1
# launchd 起的程序找不到虚拟环境里的 python3；系统自带的那个没装开发者工具时会弹安装窗口。
export PATH="${PWD}/.venv/bin:${PATH}"

exec "ops/${ACTION}.sh" "$@"
