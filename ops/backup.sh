#!/usr/bin/env bash
# 在线备份：四个 SQLite 库（sqlite3 .backup，不停服）+ 中继的块文件，按天归档并轮转。
#
# 必填环境变量（没有默认值，缺失即报错退出）：
#   RELAY_DB_PATH             中继库文件路径，如 /data/relay/relay.db
#   SQUEEZE_DB_PATH           妖币雷达库文件路径，如 /data/squeeze/squeeze.db
#   MARKET_DB_PATH            行情服务库文件路径，如 /data/market/market.db
#   CHAIN_DB_PATH             链上服务库文件路径，如 /data/chain/chain.db
#   RELAY_BLOCKS_DIR          块文件目录，如 /data/relay/blocks
#   BACKUP_DIR                备份根目录；每天一个子目录 YYYY-MM-DD（UTC）
#   BACKUP_KEEP_DAYS          保留最近多少天的备份目录（正整数）
#   BACKUP_SQLITE_TIMEOUT_MS  遇到写锁时的等待毫秒数（非负整数）
# 可选：
#   BACKUP_DATE               覆盖归档日期（YYYY-MM-DD），补跑与测试用
#   BACKUP_ARCHIVE            1 = 把中继的快照归档库也备份上，每七天一份；0 或不设 = 不备份
#   RELAY_ARCHIVE_DB_PATH     快照归档库文件路径，BACKUP_ARCHIVE=1 时必填
#
# 退出码：0 全部成功；1 至少一项失败（其余项照常备份）；2 配置错误。
# 日志：每行一个 JSON 对象，写到标准错误。兼容 bash 3.2（macOS）与 GNU/BSD 工具。
set -euo pipefail

readonly SERVICE="backup"
readonly DATE_PATTERN='^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
readonly ARCHIVE_NAME="relay_archive"
readonly ARCHIVE_EVERY_DAYS=7
readonly EXIT_FAILED=1
readonly EXIT_CONFIG=2

json_escape() {
  # 转义反斜杠、双引号，并把换行与制表符压成空格，保证一行一个合法 JSON。
  printf '%s' "$1" | tr '\n\r\t' '   ' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

log() {
  # log <level> <event> [key=value ...]
  local level="$1" event="$2" line pair
  shift 2
  line="{\"ts\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",\"level\":\"${level}\""
  line="${line},\"service\":\"${SERVICE}\",\"event\":\"$(json_escape "${event}")\""
  for pair in "$@"; do
    line="${line},\"$(json_escape "${pair%%=*}")\":\"$(json_escape "${pair#*=}")\""
  done
  printf '%s}\n' "${line}" >&2
}

die_config() {
  log error "config.invalid" "reason=$1"
  exit "${EXIT_CONFIG}"
}

require_env() {
  local name
  for name in "$@"; do
    if [ -z "${!name:-}" ]; then die_config "缺少环境变量 ${name}"; fi
  done
}

validate_config() {
  require_env RELAY_DB_PATH SQUEEZE_DB_PATH MARKET_DB_PATH CHAIN_DB_PATH RELAY_BLOCKS_DIR BACKUP_DIR \
    BACKUP_KEEP_DAYS BACKUP_SQLITE_TIMEOUT_MS
  if ! printf '%s' "${BACKUP_KEEP_DAYS}" | grep -Eq '^[1-9][0-9]*$'; then
    die_config "BACKUP_KEEP_DAYS 必须是正整数，当前为 ${BACKUP_KEEP_DAYS}"
  fi
  if ! printf '%s' "${BACKUP_SQLITE_TIMEOUT_MS}" | grep -Eq '^[0-9]+$'; then
    die_config "BACKUP_SQLITE_TIMEOUT_MS 必须是非负整数，当前为 ${BACKUP_SQLITE_TIMEOUT_MS}"
  fi
  if ! printf '%s' "${BACKUP_DAY}" | grep -Eq "${DATE_PATTERN}"; then
    die_config "BACKUP_DATE 必须是 YYYY-MM-DD，当前为 ${BACKUP_DAY}"
  fi
  # 路径会被拼进 sqlite3 的点命令，单引号会破坏引用，直接拒绝。
  case "${RELAY_DB_PATH}${SQUEEZE_DB_PATH}${MARKET_DB_PATH}${CHAIN_DB_PATH}${BACKUP_DIR}" in
    *"'"*) die_config "路径中不允许出现单引号" ;;
  esac
  if ! command -v sqlite3 >/dev/null 2>&1; then die_config "找不到 sqlite3 命令"; fi
}

validate_archive_config() {
  case "${BACKUP_ARCHIVE:-0}" in
    0) return 0 ;;
    1) require_env RELAY_ARCHIVE_DB_PATH ;;
    *) die_config "BACKUP_ARCHIVE 只能是 0 或 1，当前为 ${BACKUP_ARCHIVE}" ;;
  esac
  case "${RELAY_ARCHIVE_DB_PATH}" in
    *"'"*) die_config "路径中不允许出现单引号" ;;
  esac
}

file_size() {
  wc -c <"$1" | tr -d '[:space:]'
}

backup_db() {
  # backup_db <名称> <源库路径>：在线备份 → 完整性校验 → 移入当天目录。失败返回 1。
  local name="$1" src="$2"
  local tmp="${TMP_DIR}/${name}.db" dst="${DAY_DIR}/${name}.db" check
  log info "db.start" "name=${name}" "src=${src}" "dst=${dst}"
  if [ ! -f "${src}" ]; then
    log error "db.missing" "name=${name}" "src=${src}"
    return 1
  fi
  # 先开一个读事务固定快照再拷：.backup 是逐段拷的，中途只要别的进程提交过就从头再来，
  # 拷一遍的时间长过写入间隔（链上服务每几秒落一次库）时永远拷不完。
  if ! sqlite3 "${src}" ".timeout ${BACKUP_SQLITE_TIMEOUT_MS}" "BEGIN" "SELECT count(*) FROM sqlite_master" \
    ".backup '${tmp}'" >/dev/null 2>"${TMP_DIR}/${name}.err"; then
    log error "db.backup_failed" "name=${name}" "src=${src}" "stderr=$(cat "${TMP_DIR}/${name}.err")"
    return 1
  fi
  check="$(sqlite3 "${tmp}" 'PRAGMA integrity_check;' 2>&1 || true)"
  if [ "${check}" != "ok" ]; then
    log error "db.integrity_failed" "name=${name}" "src=${src}" "result=${check}"
    rm -f "${tmp}"
    return 1
  fi
  mv -f "${tmp}" "${dst}"
  log info "db.done" "name=${name}" "dst=${dst}" "bytes=$(file_size "${dst}")"
}

backup_blocks() {
  # 块文件由中继以「临时文件 + rename」原子写入，直接打包即可拿到一致的内容。
  local tmp="${TMP_DIR}/blocks.tar.gz" dst="${DAY_DIR}/blocks.tar.gz"
  if [ ! -d "${RELAY_BLOCKS_DIR}" ]; then
    # 首次部署、发布器还没推过数据时目录可能不存在：告警但不算失败。
    log warning "blocks.missing" "src=${RELAY_BLOCKS_DIR}"
    return 0
  fi
  log info "blocks.start" "src=${RELAY_BLOCKS_DIR}" "dst=${dst}"
  if ! tar -czf "${tmp}" -C "$(dirname "${RELAY_BLOCKS_DIR}")" "$(basename "${RELAY_BLOCKS_DIR}")" 2>"${TMP_DIR}/blocks.err"; then
    log error "blocks.failed" "src=${RELAY_BLOCKS_DIR}" "stderr=$(cat "${TMP_DIR}/blocks.err")"
    return 1
  fi
  mv -f "${tmp}" "${dst}"
  log info "blocks.done" "dst=${dst}" "bytes=$(file_size "${dst}")"
}

recent_archive_day() {
  # 七天之内（不含当天）最近一份归档库备份的日期；没有则输出空。日期加减借 sqlite3，GNU 与 BSD 的 date 写法不同。
  local cutoff day
  cutoff="$(sqlite3 :memory: "SELECT date('${BACKUP_DAY}', '-$((ARCHIVE_EVERY_DAYS - 1)) days');")"
  ls -1 "${BACKUP_DIR}" | grep -E "${DATE_PATTERN}" | sort -r | while IFS= read -r day; do
    if [[ "${day}" < "${cutoff}" ]]; then break; fi
    if [[ "${day}" < "${BACKUP_DAY}" ]] && [ -f "${BACKUP_DIR}/${day}/${ARCHIVE_NAME}.db" ]; then
      printf '%s' "${day}"
      break
    fi
  done
}

backup_archive() {
  # 归档库体量大、可丢失：默认不备份，打开后每七天一份。上一份被轮转掉了就提前补。
  local last
  if [ "${BACKUP_ARCHIVE:-0}" != "1" ]; then return 0; fi
  last="$(recent_archive_day)"
  if [ -n "${last}" ]; then
    log info "archive.skipped" "last=${last}" "every_days=${ARCHIVE_EVERY_DAYS}"
    return 0
  fi
  backup_db "${ARCHIVE_NAME}" "${RELAY_ARCHIVE_DB_PATH}"
}

rotate() {
  # 只动名字形如 YYYY-MM-DD 的子目录，按名字排序保留最新的 BACKUP_KEEP_DAYS 个。
  local days total excess day
  days="$(ls -1 "${BACKUP_DIR}" | grep -E "${DATE_PATTERN}" | sort || true)"
  total="$(printf '%s\n' "${days}" | grep -c . || true)"
  excess=$((total - BACKUP_KEEP_DAYS))
  log info "rotate.start" "total=${total}" "keep=${BACKUP_KEEP_DAYS}"
  if [ "${excess}" -le 0 ]; then return 0; fi
  printf '%s\n' "${days}" | head -n "${excess}" | while IFS= read -r day; do
    if [ -d "${BACKUP_DIR}/${day}" ]; then
      rm -rf "${BACKUP_DIR:?}/${day}"
      log info "rotate.removed" "dir=${BACKUP_DIR}/${day}"
    fi
  done
}

cleanup() {
  if [ -n "${TMP_DIR:-}" ] && [ -d "${TMP_DIR}" ]; then rm -rf "${TMP_DIR}"; fi
}

main() {
  local failures=0
  BACKUP_DAY="${BACKUP_DATE:-$(date -u +%Y-%m-%d)}"
  validate_config
  validate_archive_config
  DAY_DIR="${BACKUP_DIR}/${BACKUP_DAY}"
  log info "backup.start" "day=${BACKUP_DAY}" "backup_dir=${BACKUP_DIR}" "keep_days=${BACKUP_KEEP_DAYS}"

  if ! mkdir -p "${DAY_DIR}"; then
    log error "backup.mkdir_failed" "dir=${DAY_DIR}"
    exit "${EXIT_FAILED}"
  fi
  TMP_DIR="$(mktemp -d "${BACKUP_DIR}/.tmp.XXXXXX")"
  trap cleanup EXIT

  backup_db relay "${RELAY_DB_PATH}" || failures=$((failures + 1))
  backup_db squeeze "${SQUEEZE_DB_PATH}" || failures=$((failures + 1))
  backup_db market "${MARKET_DB_PATH}" || failures=$((failures + 1))
  backup_db chain "${CHAIN_DB_PATH}" || failures=$((failures + 1))
  backup_blocks || failures=$((failures + 1))
  backup_archive || failures=$((failures + 1))
  rotate || {
    log error "rotate.failed" "backup_dir=${BACKUP_DIR}"
    failures=$((failures + 1))
  }

  if [ "${failures}" -gt 0 ]; then
    log error "backup.failed" "day=${BACKUP_DAY}" "failures=${failures}"
    exit "${EXIT_FAILED}"
  fi
  log info "backup.done" "day=${BACKUP_DAY}" "dir=${DAY_DIR}"
}

main "$@"
