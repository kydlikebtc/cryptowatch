#!/usr/bin/env bash
# 从 backup.sh 的某份备份恢复：先把要恢复的东西全部解压、校验好，再一次换上；中途失败全部复原。
# 要先停掉用到这些库的服务。在 backup 容器里执行，写出来的文件属主因此与服务一致：
#   docker compose -f ops/compose.yml --profile tools run --rm backup restore.sh 2026-01-05
#
# 用法：
#   restore.sh                  列出可用的日期、命名备份与各自的内容，不改任何东西
#   restore.sh <备份>           恢复四个库与块文件；<备份> 是日期 YYYY-MM-DD，或命名备份的名字
#   restore.sh <备份> <库名…>   只恢复点名的：relay squeeze market chain blocks relay_archive market_raw
#
# 必填环境变量（含义同 backup.sh，缺失即报错退出）：
#   RELAY_DB_PATH SQUEEZE_DB_PATH MARKET_DB_PATH CHAIN_DB_PATH RELAY_BLOCKS_DIR BACKUP_DIR BACKUP_SQLITE_TIMEOUT_MS
# 可选：
#   RELAY_ARCHIVE_DB_PATH     恢复 relay_archive 时必填
#   MARKET_RAW_DB_PATH        恢复 market_raw 时必填
#   RELAY_CODE_PEPPER         与备份里的指纹核对，不一致就拒绝恢复中继库
#   RESTORE_FORCE             1 = 跳过「服务是否仍在运行」的检测；只在确认服务都已停下时用。要传进容器里：
#                             docker compose -f ops/compose.yml --profile tools run --rm -e RESTORE_FORCE=1 backup restore.sh <备份>
#
# 原有的库与块目录不删，改名为 <原名>.before-restore-<UTC 时间戳> 留在原处。
# 退出码：0 成功；1 校验不过或替换失败（线上数据保持原样）；2 参数或配置错误。
set -euo pipefail
# 库里有订阅码哈希与会话：只让属主读。
umask 077

readonly SERVICE="restore"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-lib.sh"
if [ ! -r "${LIB}" ]; then
  printf '{"level":"error","service":"%s","event":"config.invalid","reason":"同目录下找不到 backup-lib.sh"}\n' "${SERVICE}" >&2
  exit 2
fi
# shellcheck source=ops/backup-lib.sh
. "${LIB}"

readonly DEFAULT_NAMES="relay squeeze market chain blocks"
readonly STAGE_PREFIX=".restore-tmp"
readonly STOP_HINT="先停服务：docker compose -f ops/compose.yml stop relay squeeze market chain"

NAMES=()
STAGED=()     # 与 NAMES 一一对应：校验好、等着换上的文件或目录
STAGE_DIRS=() # 退出时要清掉的临时目录
MOVED_FROM=() # 做过的改名，复原时倒着做回去
MOVED_TO=()
COMMITTED=0
STAMP=""
RERUN_ARGS="" # 提示重跑时照抄的参数；都校验过，不含要转义的字符

target_path() {
  # 某个名字在线上的位置。
  case "$1" in
    relay) printf '%s' "${RELAY_DB_PATH}" ;;
    squeeze) printf '%s' "${SQUEEZE_DB_PATH}" ;;
    market) printf '%s' "${MARKET_DB_PATH}" ;;
    chain) printf '%s' "${CHAIN_DB_PATH}" ;;
    blocks) printf '%s' "${RELAY_BLOCKS_DIR%/}" ;;
    *) optional_path "$1" ;;
  esac
}

wants() {
  # wants <名字>：这次要不要恢复它。
  case " ${NAMES[*]-} " in *" $1 "*) return 0 ;; esac
  return 1
}

parse_args() {
  # parse_args <日期或名字> [库名...]：填好 NAMES，重复的只算一次。
  local name vars
  if ! matches "${LABEL}" "${DATE_PATTERN}" && ! matches "${LABEL}" "${NAME_PATTERN}"; then
    die_config "第一个参数必须是日期 YYYY-MM-DD 或命名备份的名字，当前为 ${LABEL}"
  fi
  shift
  # shellcheck disable=SC2086 # 默认清单要按空格拆开
  if [ "$#" -eq 0 ]; then set -- ${DEFAULT_NAMES}; fi
  for name in "$@"; do
    case " ${DEFAULT_NAMES} ${OPTIONAL_DBS} " in
      *" ${name} "*) ;;
      *) die_config "不认得的库名 ${name}，可用：${DEFAULT_NAMES} ${OPTIONAL_DBS}" ;;
    esac
    if vars="$(optional_vars "${name}")"; then require_env "${vars#* }"; fi
    if ! wants "${name}"; then NAMES+=("${name}"); fi
  done
}

warn_if_shrunk() {
  # 备份时就发现这份比之前小很多：可能是源库被清空之后才备份的。是否要它由人决定，不拦。
  local day="" bytes=""
  if ! is_shrunk "${SOURCE_DIR}" "$1"; then return 0; fi
  read -r day bytes <"${SOURCE_DIR}/$1.shrunk" || true
  log warning "restore.shrunk" "name=$1" "label=${LABEL}" "previous_day=${day}" "previous_bytes=${bytes}" \
    "reason=这份 $1 比 ${day} 的小一半以上，可能是库被清空之后才备份的；拿不准就改用 ${day} 的"
}

check_sources() {
  # check_sources <是否点了名>：要恢复的每一样在那份备份里都得有，而且读得了。
  local explicit="$1" name path contents rc=0
  local found=()
  if ! require_access "${BACKUP_DIR}" || ! require_access "${SOURCE_DIR}"; then return 1; fi
  if [ ! -d "${SOURCE_DIR}" ]; then
    log error "restore.label_missing" "label=${LABEL}" "backup_dir=${BACKUP_DIR}" \
      "hint=先看有哪些备份：${RUN_TOOL} backup restore.sh"
    return 1
  fi
  for name in "${NAMES[@]}"; do
    if path="$(artifact_path "${SOURCE_DIR}" "${name}")"; then
      if ! require_access "${path}"; then rc=1; fi
      warn_if_shrunk "${name}"
      found+=("${name}")
    elif [ "${name}" = blocks ] && [ "${explicit}" -eq 0 ]; then
      # 还没有任何块时备份照样算成功，不能因此让整份备份恢复不了。
      log warning "restore.blocks_absent" "label=${LABEL}" "reason=这份备份里没有块文件，线上的块目录保持不动"
    else
      contents="$(contents_of "${LABEL}")"
      log error "restore.missing" "name=${name}" "label=${LABEL}" "available=${contents:-（空）}" \
        "hint=只恢复其中几样时，把库名写在 ${LABEL} 后面"
      rc=1
    fi
  done
  if [ "${rc}" -eq 0 ]; then NAMES=("${found[@]}"); fi
  return "${rc}"
}

check_pepper() {
  # 中继库里只有 HMAC(胡椒, 订阅码)：胡椒换了，库恢复得再完整，所有订阅码也都对不上。
  local file expected actual
  if ! wants relay; then return 0; fi
  if ! file="$(artifact_path "${SOURCE_DIR}" pepper)"; then
    log warning "restore.pepper_unchecked" "reason=备份里没有胡椒指纹，请自行确认 ops/.env 里的 RELAY_CODE_PEPPER 与备份时相同"
    return 0
  fi
  if [ -z "${RELAY_CODE_PEPPER:-}" ]; then
    log warning "restore.pepper_unchecked" "reason=没有给 RELAY_CODE_PEPPER，无法与备份里的指纹核对"
    return 0
  fi
  if ! require_access "${file}"; then return 1; fi
  expected="$(tr -d '[:space:]' <"${file}")"
  if ! actual="$(pepper_fingerprint 2>&1)"; then
    log error "restore.pepper_failed" "reason=算不出胡椒指纹（需要 python3）" "stderr=${actual}"
    return 1
  fi
  if [ "${actual}" != "${expected}" ]; then
    log error "restore.pepper_mismatch" "backup_fingerprint=${expected}" "current_fingerprint=${actual}" \
      "reason=胡椒与备份时不同，恢复后所有订阅码都会失效，请先放回原来的 ops/.env"
    return 1
  fi
  log info "restore.pepper_ok" "fingerprint=${actual}"
}

check_access() {
  # 线上的库归了 root 时，SQLite 报的「打不开」和损坏一个样。改回属主就好，不该回退到旧备份；强制开关也不跳过这一步。
  local name db path rc=0
  for name in "${NAMES[@]}"; do
    db="$(target_path "${name}")"
    if ! require_access "$(dirname "${db}")" w; then
      rc=1
      continue
    fi
    if [ "${name}" = blocks ]; then continue; fi
    for path in "${db}" "${db}-wal" "${db}-shm" "${db}-journal"; do
      if ! require_access "${path}" w; then rc=1; fi
    done
  done
  return "${rc}"
}

check_idle() {
  # 服务开着库时换文件，它会继续写已被改名的旧文件，恢复等于没做。
  # WAL 库的每个连接即使空闲也一直持有共享锁，独占不了就说明有人在用。
  # 例外是 2026-12-24 之前的版本留下的 squeeze 库：还是回滚日志模式，只在读写的瞬间持锁，
  # 独占得了也不说明服务停了，只能请人确认。新版本启动时会把它转成 WAL。
  local name db out rc=0
  if [ "${RESTORE_FORCE:-0}" = 1 ]; then
    log warning "restore.forced" "reason=按 RESTORE_FORCE=1 跳过了服务是否仍在运行的检测"
    return 0
  fi
  for name in "${NAMES[@]}"; do
    db="$(target_path "${name}")"
    if [ "${name}" = blocks ] || [ ! -f "${db}" ]; then continue; fi
    if out="$(probe_db "${db}")"; then
      if [ "${out}" = wal ]; then
        log info "restore.idle" "name=${name}" "db=${db}"
      else
        log warning "restore.idle_unknown" "name=${name}" "db=${db}" "journal_mode=${out}" \
          "reason=这是 2026-12-24 之前的版本留下的旧库（不是 WAL），空闲时不持锁，判断不了是否有服务在用，请确认 ${name} 已停"
      fi
      continue
    fi
    rc=1
    case "${out}" in
      *locked*) log error "restore.in_use" "name=${name}" "db=${db}" "stderr=${out}" "hint=${STOP_HINT}" ;;
      *)
        log error "restore.in_use_unknown" "name=${name}" "db=${db}" "stderr=${out}" \
          "hint=线上的库打不开（可能已损坏），判断不了是否有服务在用。${STOP_HINT} ；确认都停下后执行：${RUN_TOOL} -e RESTORE_FORCE=1 backup restore.sh ${RERUN_ARGS}"
        ;;
    esac
  done
  return "${rc}"
}

unpack() {
  # unpack <名字> <备份产物> <临时目录>：解压到临时目录并校验。产物放在 <临时目录>/<名字>。
  local name="$1" src="$2" dir="$3" check
  if [ "${name}" = blocks ]; then
    if ! tar -xzf "${src}" -C "${dir}" 2>"${dir}/err" || [ ! -d "${dir}/blocks" ]; then
      log error "restore.unpack_failed" "name=${name}" "src=${src}" "stderr=$(read_err "${dir}/err")"
      return 1
    fi
    # 旧归档里可能混有中继写到一半的临时文件。
    find "${dir}/blocks" -type f -name '.*' -exec rm -f {} +
    return 0
  fi
  case "${src}" in
    *.gz) gzip -dc "${src}" >"${dir}/${name}" 2>"${dir}/err" || check=failed ;;
    *) cat "${src}" >"${dir}/${name}" 2>"${dir}/err" || check=failed ;;
  esac
  if [ -n "${check:-}" ]; then
    log error "restore.unpack_failed" "name=${name}" "src=${src}" "stderr=$(read_err "${dir}/err")"
    return 1
  fi
  check="$(inspect_db "${dir}/${name}")"
  case "${check}" in
    ok) return 0 ;;
    empty) log error "restore.empty" "name=${name}" "src=${src}" "reason=备份里的库一张表都没有，换一份备份" ;;
    *) log error "restore.integrity_failed" "name=${name}" "src=${src}" "result=${check}" ;;
  esac
  return 1
}

stage_item() {
  # stage_item <名字>：在目标所在的卷里准备好要换上的那份，之后只剩改名（同一文件系统，瞬间完成）。
  local name="$1" src parent dir raw err
  src="$(artifact_path "${SOURCE_DIR}" "${name}")"
  parent="$(dirname "$(target_path "${name}")")"
  if [ ! -d "${parent}" ]; then
    log error "restore.target_dir_missing" "name=${name}" "dir=${parent}" "hint=数据卷没有挂上，或路径配错了"
    return 1
  fi
  case "${src}" in
    *.gz)
      if ! err="$(gzip -t "${src}" 2>&1)"; then
        log error "restore.gzip_failed" "name=${name}" "src=${src}" "stderr=${err}" "reason=压缩包损坏，换一份备份"
        return 1
      fi
      raw="$(gzip -dc "${src}" | wc -c | tr -d '[:space:]')"
      ;;
    *) raw="$(file_size "${src}")" ;;
  esac
  if ! has_space "restore.no_space" "${name}" "${parent}" "${raw}"; then return 1; fi
  if ! dir="$(mktemp -d "${parent}/${STAGE_PREFIX}.XXXXXX")"; then
    log error "restore.mktemp_failed" "name=${name}" "dir=${parent}"
    return 1
  fi
  STAGE_DIRS+=("${dir}")
  if ! unpack "${name}" "${src}" "${dir}"; then return 1; fi
  STAGED+=("${dir}/${name}")
  log info "restore.staged" "name=${name}" "src=${src}" "raw_bytes=${raw}"
}

stage_all() {
  # 一次报全所有问题，不在第一个错误处停下。
  local name rc=0
  for name in "${NAMES[@]}"; do
    remove_stale_tmp "$(dirname "$(target_path "${name}")")" "${STAGE_PREFIX}.*"
    stage_item "${name}" || rc=1
  done
  return "${rc}"
}

choose_stamp() {
  # 同一秒内恢复两次时时间戳会重复，后一次会盖掉前一次保留的旧库：等到不重复为止。
  local name taken
  while :; do
    STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
    taken=0
    for name in "${NAMES[@]}"; do
      if [ -e "$(target_path "${name}").before-restore-${STAMP}" ]; then taken=1; fi
    done
    if [ "${taken}" -eq 0 ]; then return 0; fi
    sleep 1
  done
}

move() {
  # move <从> <到>：先登记再改名，在两者之间被终止也能复原。
  local err
  MOVED_FROM+=("$1")
  MOVED_TO+=("$2")
  if ! err="$(mv "$1" "$2" 2>&1)"; then
    log error "restore.move_failed" "from=$1" "to=$2" "stderr=${err}"
    return 1
  fi
}

swap_item() {
  # swap_item <名字> <准备好的那份>：旧的连同附属文件改名留下，新的改名就位。
  local dst saved ext
  dst="$(target_path "$1")"
  saved="${dst}.before-restore-${STAMP}"
  # 附属文件必须一起移走：留在原处会被 SQLite 当成新库的日志回放进去，把库弄坏。
  # 附属文件跟着旧库改名（<旧库新名>-wal），旧库单独打开时，还没合并的数据仍在。
  for ext in "" -wal -shm -journal; do
    if [ -e "${dst}${ext}" ]; then move "${dst}${ext}" "${saved}${ext}" || return 1; fi
  done
  move "$2" "${dst}" || return 1
  log info "restore.swapped" "name=$1" "dst=${dst}"
}

rollback() {
  local i from to rc=0
  for ((i = ${#MOVED_TO[@]} - 1; i >= 0; i--)); do
    from="${MOVED_FROM[i]}"
    to="${MOVED_TO[i]}"
    if [ -e "${from}" ] || [ ! -e "${to}" ]; then continue; fi # 登记了但没有真的改成名
    if ! mv "${to}" "${from}"; then
      log error "restore.rollback_failed" "from=${to}" "to=${from}" "hint=请手工把前者改名为后者"
      rc=1
    fi
  done
  if [ "${rc}" -eq 0 ]; then log warning "restore.rolled_back" "label=${LABEL}" "reason=替换没有全部完成，线上数据已恢复原状"; fi
}

on_exit() {
  # 复原做到一半被第二次信号打断，线上就会新旧混着。
  trap '' HUP INT TERM
  local dir
  if [ "${COMMITTED}" -eq 0 ] && [ "${#MOVED_TO[@]}" -gt 0 ]; then rollback; fi
  for dir in ${STAGE_DIRS[@]+"${STAGE_DIRS[@]}"}; do rm -rf "${dir}"; done
}

report_done() {
  local name saved command
  for name in "${NAMES[@]}"; do
    saved="$(target_path "${name}").before-restore-${STAMP}"
    if [ ! -e "${saved}" ]; then continue; fi
    command="${RUN_TOOL} backup sh -c \"rm -rf '${saved}'*\""
    log info "restore.old_kept" "name=${name}" "path=${saved}" "hint=确认恢复无误后删除旧的：${command}"
    # 日志是 JSON，里面的双引号带着反斜杠，照抄会坏：标准输出再给一份原样的。
    printf '确认恢复无误后，删除保留的旧 %s：\n%s\n' "${name}" "${command}"
  done
  if wants relay; then
    log warning "restore.relay_reverted" \
      "hint=中继库回到了 ${LABEL} 这份备份的状态：此后做过的吊销、延期、踢人与新发的订阅码都已回退，需要的请重新操作"
  fi
  log info "restore.done" "label=${LABEL}" "names=${NAMES[*]}" \
    "hint=平时恢复：现在可以启动服务 docker compose -f ops/compose.yml up -d --no-build；正在回滚版本：先别启动，接着做 README「更新版本」回滚的第 2 步，否则新版会把刚恢复的库再升级一遍"
}

fail() {
  log error "restore.failed" "label=${LABEL}" "stage=$1" "reason=$2"
  exit "${EXIT_FAILED}"
}

swap_all() {
  local i
  choose_stamp
  flush_disk
  for ((i = 0; i < ${#NAMES[@]}; i++)); do
    swap_item "${NAMES[i]}" "${STAGED[i]}" || return 1
  done
  flush_disk
  # 过了这一行就算完成：之后再来的信号既不该复原，也不该把提示打断。
  trap '' HUP INT TERM
  COMMITTED=1
}

main() {
  local explicit=0
  validate_common_config
  case "${RESTORE_FORCE:-0}" in
    0 | 1) ;;
    *) die_config "RESTORE_FORCE 只能是 0 或 1，当前为 ${RESTORE_FORCE}" ;;
  esac
  if [ "$#" -eq 0 ]; then
    list_backups || exit "${EXIT_FAILED}"
    return 0
  fi
  LABEL="$1"
  SOURCE_DIR="${BACKUP_DIR}/${LABEL}"
  if [ "$#" -gt 1 ]; then explicit=1; fi
  parse_args "$@"
  RERUN_ARGS="$*"
  log info "restore.start" "label=${LABEL}" "names=${NAMES[*]}" "force=${RESTORE_FORCE:-0}"
  trap on_exit EXIT
  trap 'trap "" HUP INT TERM; exit "${EXIT_FAILED}"' HUP INT TERM

  check_sources "${explicit}" || fail sources "备份里缺少要恢复的内容或读不了，线上数据没有动"
  check_pepper || fail pepper "胡椒核对没有通过，线上数据没有动"
  check_access || fail access "线上的库或目录权限不对。先按提示改好权限再看服务是否恢复正常，多半不需要恢复备份"
  check_idle || fail idle "不能确认服务已经停下，线上数据没有动"
  stage_all || fail stage "备份没有全部通过校验，线上数据没有动"
  # 解压校验要花时间，期间服务可能又被拉起来：换之前再确认一次。
  check_idle || fail idle "不能确认服务已经停下，线上数据没有动"
  swap_all || fail swap "替换中途失败"
  report_done
}

main "$@"
