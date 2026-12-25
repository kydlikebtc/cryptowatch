#!/usr/bin/env bash
# 在线备份：四个 SQLite 库（sqlite3 .backup，不停服）+ 中继的块文件，按天归档并轮转。
# 每天的目录：{relay,squeeze,market,chain}.db.gz、blocks.tar.gz、pepper.fingerprint，
# 可选 relay_archive.db.gz 与 market_raw.db.gz。
# 恢复用同目录的 restore.sh。
#
# 用法：
#   backup.sh          定时备份：写到当天（UTC）的日期目录，同一天重跑会覆盖，超出保留天数的轮转掉。
#                      某个库突然小了一半以上时告警并落标记 <库名>.shrunk，缩水前的那份不会被覆盖或轮转掉
#   backup.sh <名字>   命名备份：写到 BACKUP_DIR/<名字>/，升级前手动留底用。已有的不覆盖，不参与轮转，不用了要手工删
#                      名字：小写字母开头，其余为字母、数字、点、下划线、连字符，最长 64 个字符
#
# 必填环境变量（没有默认值，缺失即报错退出）：
#   RELAY_DB_PATH             中继库文件路径，如 /data/relay/relay.db
#   SQUEEZE_DB_PATH           妖币雷达库文件路径，如 /data/squeeze/squeeze.db
#   MARKET_DB_PATH            行情服务库文件路径，如 /data/market/market.db
#   CHAIN_DB_PATH             链上服务库文件路径，如 /data/chain/chain.db
#   RELAY_BLOCKS_DIR          块文件目录，如 /data/relay/blocks
#   BACKUP_DIR                备份根目录；每天一个子目录 YYYY-MM-DD（UTC）
#   BACKUP_KEEP_DAYS          保留最近多少天的备份目录（正整数）；某种产物的最后一份不受此限
#   BACKUP_SQLITE_TIMEOUT_MS  遇到写锁时的等待毫秒数（非负整数）
# 可选：
#   BACKUP_DATE               覆盖归档日期（YYYY-MM-DD），补跑与测试用
#   BACKUP_ARCHIVE            1 = 把中继的快照归档库也备份上，每七天一份（命名备份每次都带）；0 或不设 = 不备份
#   RELAY_ARCHIVE_DB_PATH     快照归档库文件路径，BACKUP_ARCHIVE=1 时必填
#   BACKUP_MARKET_RAW         1 = 把行情服务的原始快照归档库也备份上，间隔同上；0 或不设 = 不备份
#   MARKET_RAW_DB_PATH        原始快照归档库文件路径，BACKUP_MARKET_RAW=1 时必填
#   RELAY_CODE_PEPPER         订阅码胡椒：只写它的指纹，供恢复时核对；胡椒本身不进备份也不进日志
#   BACKUP_STATUS_PATH        定时备份结束时（成败都算）把结果写到这个文件，中继据此告警；写不进去不影响退出码
#   BACKUP_AFTER_COMMAND      备份结束后（部分失败也算，配置错误不算）用 bash 执行的命令，例如同步到别处。
#                             结果已经写好才执行，它失败只记 after.failed 告警，不改退出码。命令里可以用：
#                               BACKUP_RESULT       ok 或 failed：这次备份成没成
#                               BACKUP_RESULT_DIR   这次写到的目录；BACKUP_LABEL 是它的名字（日期或命名备份的名字）
#                               BACKUP_DIR          备份根目录
#                             拿不到胡椒。标准输出与标准错误都进日志，命令自己不要打印凭据
#   BACKUP_AFTER_TIMEOUT_S    收尾命令最多跑多少秒，默认 3600；到时终止
#
# 退出码：0 全部成功；1 至少一项失败（其余项照常备份）；2 配置错误。
set -euo pipefail
# 备份里有订阅码哈希与会话：只让属主读。
umask 077

readonly SERVICE="backup"
LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-lib.sh"
if [ ! -r "${LIB}" ]; then
  printf '{"level":"error","service":"%s","event":"config.invalid","reason":"同目录下找不到 backup-lib.sh"}\n' "${SERVICE}" >&2
  exit 2
fi
# shellcheck source=ops/backup-lib.sh
. "${LIB}"

readonly ARCHIVE_EVERY_DAYS=7
readonly BLOCK_COPY_ATTEMPTS=3
readonly AFTER_KILL_GRACE_S=10
FAILURES=0
KEPT_EARLIER="" # 这次没有替换、仍是当天早些时候那份的库名
SHRUNK=""       # 比之前小很多的库名，空格相连

parse_args() {
  # parse_args [名字]：定下这次写到哪个目录。
  if [ "$#" -gt 1 ]; then die_config "最多一个参数（命名备份的名字），收到 $# 个"; fi
  BACKUP_DAY="${BACKUP_DATE:-$(date -u +%Y-%m-%d)}"
  BACKUP_NAME="${1:-}"
  if [ "$#" -eq 1 ] && ! matches "${BACKUP_NAME}" "${NAME_PATTERN}"; then
    die_config "备份的名字不合规：${BACKUP_NAME}。要小写字母开头，其余为字母、数字、点、下划线、连字符，最长 64 个字符"
  fi
  LABEL="${BACKUP_NAME:-${BACKUP_DAY}}"
}

check_target() {
  # 备份目录要读得了也写得了；命名备份是手动留的底，绝不覆盖。
  local contents
  require_access "${BACKUP_DIR}" w || exit "${EXIT_FAILED}"
  if [ -z "${BACKUP_NAME}" ]; then return 0; fi
  require_access "${DAY_DIR}" w || exit "${EXIT_FAILED}"
  contents="$(contents_of "${BACKUP_NAME}")"
  if [ -n "${contents}" ]; then
    die_config "名为 ${BACKUP_NAME} 的备份已经存在（${contents}），不会覆盖它；请换一个名字"
  fi
}

validate_config() {
  validate_common_config
  require_env BACKUP_KEEP_DAYS
  if ! matches "${BACKUP_KEEP_DAYS}" '^[1-9][0-9]*$'; then
    die_config "BACKUP_KEEP_DAYS 必须是正整数，当前为 ${BACKUP_KEEP_DAYS}"
  fi
  if ! matches "${BACKUP_DAY}" "${DATE_PATTERN}"; then
    die_config "BACKUP_DATE 必须是 YYYY-MM-DD，当前为 ${BACKUP_DAY}"
  fi
  local kind vars switch
  for kind in ${OPTIONAL_DBS}; do
    vars="$(optional_vars "${kind}")"
    switch="${vars% *}"
    case "${!switch:-0}" in
      0) ;;
      1) require_env "${vars#* }" ;;
      *) die_config "${switch} 只能是 0 或 1，当前为 ${!switch}" ;;
    esac
  done
  if ! matches "${BACKUP_AFTER_TIMEOUT_S:-3600}" '^[1-9][0-9]*$'; then
    die_config "BACKUP_AFTER_TIMEOUT_S 必须是正整数，当前为 ${BACKUP_AFTER_TIMEOUT_S}"
  fi
}

db_bytes() {
  # 库文件连同 -wal 的字节数：还没合并回主文件的数据也会进备份。
  local src="$1" total wal=0
  total="$(file_size "${src}")"
  if [ -f "${src}-wal" ]; then wal="$(file_size "${src}-wal" 2>/dev/null || true)"; fi
  printf '%s' $((total + ${wal:-0}))
}

snapshot_db() {
  # snapshot_db <名称> <源库> <临时副本>：在线拷出一份并做完整性校验。
  local name="$1" src="$2" tmp="$3" err="${TMP_DIR}/$1.err" check keep=off
  # 行情与链上服务停着时也留着 -wal 与 -shm，对方靠它们才能从只读挂载里打开库；这里若是最后一个关库的，默认会删掉。
  if [ -e "${src}-wal" ]; then keep=on; fi
  # 先开一个读事务固定快照再拷：.backup 是逐段拷的，中途只要别的进程提交过就从头再来，
  # 拷一遍的时间长过写入间隔（链上服务每几秒落一次库）时永远拷不完。
  if ! sqlite3 "${src}" ".timeout ${BACKUP_SQLITE_TIMEOUT_MS}" ".dbconfig no_ckpt_on_close ${keep}" \
    "BEGIN" "SELECT count(*) FROM sqlite_master" ".backup '${tmp}'" >/dev/null 2>"${err}"; then
    log error "db.backup_failed" "name=${name}" "src=${src}" "stderr=$(read_err "${err}")"
    return 1
  fi
  check="$(inspect_db "${tmp}")"
  case "${check}" in
    ok) return 0 ;;
    empty) log error "db.empty" "name=${name}" "src=${src}" "reason=库里一张表都没有，不能拿它顶替已有的好备份" ;;
    *) log error "db.integrity_failed" "name=${name}" "src=${src}" "result=${check}" ;;
  esac
  return 1
}

compress_db() {
  # compress_db <名称> <临时副本>：压缩成 <临时副本>.gz 并校验。
  local name="$1" tmp="$2" err="${TMP_DIR}/$1.err"
  if ! gzip -c "${tmp}" >"${tmp}.gz" 2>"${err}" || ! gzip -t "${tmp}.gz" 2>>"${err}"; then
    log error "db.compress_failed" "name=${name}" "stderr=$(read_err "${err}")"
    return 1
  fi
}

place_db() {
  # place_db <名称> <压缩好的临时文件> <压缩前的字节数>：原子落位到当天目录。
  # 库被清空后，服务一启动就会把表建齐，完整性校验与「有没有表」都拦不住，只能靠大小认：比正常的一份小一半以上时
  # 落一个 <名称>.shrunk 标记，轮转据此不把它当成「更新的一份」，缩水前的最后一份因此一直留着。
  local name="$1" new="$2" raw="$3" bytes base err="${TMP_DIR}/$1.err"
  local dst="${DAY_DIR}/${name}.db.gz" marker="${DAY_DIR}/${name}.shrunk"
  bytes="$(file_size "${new}")"
  base="$(shrunk_against "${name}" "${bytes}")"
  if [ -n "${base}" ]; then
    warn_shrunk "${name}" "${bytes}" "${base}"
    SHRUNK="${SHRUNK:+${SHRUNK} }${name}"
    if [ -z "${BACKUP_NAME}" ] && [ "${base%% *}" = "${BACKUP_DAY}" ]; then
      KEPT_EARLIER="${KEPT_EARLIER} ${name} "
      return 0
    fi
  fi
  # 标记先于产物：两步之间断电，宁可多留一份旧的，也不能让缩水的冒充正常的。
  if { [ -n "${base}" ] && [ -z "${BACKUP_NAME}" ] && ! printf '%s\n' "${base}" 2>"${err}" >"${marker}"; } \
    || ! mv -f "${new}" "${dst}" 2>"${err}"; then
    log error "db.place_failed" "name=${name}" "dst=${dst}" "stderr=$(read_err "${err}")"
    if [ ! -e "${dst}" ]; then rm -f "${marker}"; fi
    return 1
  fi
  if [ -z "${base}" ]; then rm -f "${marker}"; fi
  rm -f "${DAY_DIR}/${name}.db"
  log info "db.done" "name=${name}" "dst=${dst}" "raw_bytes=${raw}" "bytes=${bytes}"
}

backup_db() {
  # backup_db <名称> <源库路径>：预检空间 → 在线备份 → 校验 → 压缩落位。失败返回 1，不留半截文件。
  local name="$1" src="$2" tmp="${TMP_DIR}/$1.db" rc=0
  log info "db.start" "name=${name}" "src=${src}" "dir=${DAY_DIR}"
  # 先看所在目录进不进得去：进不去时「文件不存在」的判断是假的。
  if ! require_access "$(dirname "${src}")" x; then return 1; fi
  if [ ! -f "${src}" ]; then
    log error "db.missing" "name=${name}" "src=${src}"
    return 1
  fi
  if ! require_access "${src}"; then return 1; fi
  # 未压缩的副本与压缩产物会同时在盘上；压缩率事先不知道，按压不动算。
  if ! has_space "db.no_space" "${name}" "${BACKUP_DIR}" $(($(db_bytes "${src}") * 2)); then return 1; fi
  if ! snapshot_db "${name}" "${src}" "${tmp}" || ! compress_db "${name}" "${tmp}" \
    || ! place_db "${name}" "${tmp}.gz" "$(file_size "${tmp}")"; then
    rc=1
  fi
  rm -f "${tmp}"*
  return "${rc}"
}

copy_block() {
  # copy_block <源> <目标>：用 cat 而不是 cp——GNU cp 发现源文件刚被 rename 换掉会报错退出，
  # 而打开之后读到的总是完整的一份（旧的或新的），哪份都可以要。
  local attempt=1
  while [ "${attempt}" -le "${BLOCK_COPY_ATTEMPTS}" ]; do
    if cat "$1" 2>"${TMP_DIR}/blocks.err" >"$2"; then return 0; fi
    log info "blocks.copy_retry" "src=$1" "attempt=${attempt}"
    attempt=$((attempt + 1))
  done
  rm -f "$2"
  return 1
}

collect_blocks() {
  # collect_blocks <暂存目录>：把块文件逐个拷出来，打包时目录就不会再变；点开头的临时文件不匹配 *.json。
  local stage="$1" src
  for src in "${RELAY_BLOCKS_DIR}"/*.json; do
    if [ ! -e "${src}" ] && [ ! -L "${src}" ]; then continue; fi # 一个都没有时，通配符原样留下
    if copy_block "${src}" "${stage}/$(basename "${src}")"; then continue; fi
    if [ -e "${src}" ]; then
      log error "blocks.failed" "src=${src}" "stderr=$(read_err "${TMP_DIR}/blocks.err")"
      return 1
    fi
    log warning "blocks.file_skipped" "src=${src}" "reason=读取时文件已经不在"
  done
}

backup_blocks() {
  local stage="${TMP_DIR}/blocks" tmp="${TMP_DIR}/blocks.tar.gz" dst="${DAY_DIR}/blocks.tar.gz" count size_kb
  if ! require_access "$(dirname "${RELAY_BLOCKS_DIR}")" x; then return 1; fi
  if [ ! -d "${RELAY_BLOCKS_DIR}" ]; then
    # 首次部署、发布器还没推过数据时目录可能不存在：告警但不算失败。
    log warning "blocks.missing" "src=${RELAY_BLOCKS_DIR}"
    return 0
  fi
  if ! require_access "${RELAY_BLOCKS_DIR}"; then return 1; fi
  log info "blocks.start" "src=${RELAY_BLOCKS_DIR}" "dst=${dst}"
  size_kb="$(du -sk "${RELAY_BLOCKS_DIR}" 2>/dev/null | awk '{ print $1 }' || true)"
  if ! has_space "blocks.no_space" blocks "${BACKUP_DIR}" $((${size_kb:-0} * 1024 * 2)); then return 1; fi
  mkdir -p "${stage}"
  if ! collect_blocks "${stage}"; then return 1; fi
  count="$(find "${stage}" -type f | wc -l | tr -d '[:space:]')"
  if [ "${count}" -eq 0 ]; then
    # 空归档会被轮转当成「更新的一份」，把真正有内容的旧归档挤掉。
    log warning "blocks.empty" "src=${RELAY_BLOCKS_DIR}"
    return 0
  fi
  # COPYFILE_DISABLE 只对 macOS 的 tar 有意义：不让它往归档里塞 ._ 开头的附加文件。
  if ! COPYFILE_DISABLE=1 tar -czf "${tmp}" -C "${TMP_DIR}" blocks 2>"${TMP_DIR}/blocks.err" \
    || ! gzip -t "${tmp}" 2>>"${TMP_DIR}/blocks.err" || ! mv -f "${tmp}" "${dst}" 2>>"${TMP_DIR}/blocks.err"; then
    log error "blocks.failed" "src=${RELAY_BLOCKS_DIR}" "stderr=$(read_err "${TMP_DIR}/blocks.err")"
    return 1
  fi
  log info "blocks.done" "dst=${dst}" "files=${count}" "bytes=$(file_size "${dst}")"
}

backup_pepper() {
  # 指纹与同目录的中继库配对，所以只在中继库刚备份成功之后调用。
  local tmp="${TMP_DIR}/${PEPPER_FILE}" dst="${DAY_DIR}/${PEPPER_FILE}"
  case "${KEPT_EARLIER}" in
    *" relay "*)
      log info "pepper.unchanged" "reason=中继库保留的是当天早些时候那份，指纹也保持那时的"
      return 0
      ;;
  esac
  if [ -z "${RELAY_CODE_PEPPER:-}" ]; then
    # 当天早些时候留下的指纹可能对不上刚换上的库，宁可没有。
    rm -f "${dst}"
    log info "pepper.skipped" "reason=没有给 RELAY_CODE_PEPPER，恢复时无法核对胡椒"
    return 0
  fi
  if ! pepper_fingerprint >"${tmp}" 2>"${TMP_DIR}/pepper.err" || ! mv -f "${tmp}" "${dst}" 2>>"${TMP_DIR}/pepper.err"; then
    log error "pepper.failed" "dst=${dst}" "stderr=$(read_err "${TMP_DIR}/pepper.err")"
    return 1
  fi
  log info "pepper.done" "dst=${dst}"
}

recent_optional_day() {
  # recent_optional_day <可选库>：七天之内（不含当天）最近一份的日期；没有则输出空。
  # 日期加减借 sqlite3，GNU 与 BSD 的 date 写法不同。
  local kind="$1" cutoff day
  cutoff="$(sqlite3 :memory: "SELECT date('${BACKUP_DAY}', '-$((ARCHIVE_EVERY_DAYS - 1)) days');")"
  for day in $(backup_days); do
    if [[ "${day}" < "${cutoff}" ]]; then break; fi
    if [[ "${day}" < "${BACKUP_DAY}" ]] && artifact_path "${BACKUP_DIR}/${day}" "${kind}" >/dev/null; then
      printf '%s' "${day}"
      break
    fi
  done
}

backup_optional() {
  # backup_optional <可选库>：体量大，默认不备份，打开后每七天一份；命名备份要自成一套，每次都带。
  local kind="$1" last=""
  if ! optional_enabled "${kind}"; then return 0; fi
  if [ -z "${BACKUP_NAME}" ]; then last="$(recent_optional_day "${kind}")"; fi
  if [ -n "${last}" ]; then
    log info "archive.skipped" "name=${kind}" "last=${last}" "every_days=${ARCHIVE_EVERY_DAYS}"
    return 0
  fi
  backup_db "${kind}" "$(optional_path "${kind}")"
}

last_copy_of() {
  # last_copy_of <日期> <更新的、会保留的日期...>：该目录里哪些产物在后者中一份都没有，逗号相连。
  # 带缩水标记的不能顶替正常的；它自己则有任何更新的一份就可以删，否则缩水之后的每一天都会留下来。
  local day="$1" kind other found out="" own_shrunk
  shift
  for kind in ${ARTIFACT_KINDS}; do
    # 可选备份关着就不会再有更新的一份：还当它是要保的，那一整天会永远留着。
    if is_optional "${kind}" && ! optional_enabled "${kind}"; then continue; fi
    if ! artifact_path "${BACKUP_DIR}/${day}" "${kind}" >/dev/null; then continue; fi
    found=0
    own_shrunk=0
    if is_shrunk "${BACKUP_DIR}/${day}" "${kind}"; then own_shrunk=1; fi
    for other in "$@"; do
      if [ "${own_shrunk}" -eq 0 ] && is_shrunk "${BACKUP_DIR}/${other}" "${kind}"; then continue; fi
      if artifact_path "${BACKUP_DIR}/${other}" "${kind}" >/dev/null; then
        found=1
        break
      fi
    done
    if [ "${found}" -eq 0 ]; then out="${out:+${out},}${kind}"; fi
  done
  printf '%s' "${out}"
}

rotate() {
  # rotate <阶段>：只动名字形如 YYYY-MM-DD 的子目录。从新到旧看：前 BACKUP_KEEP_DAYS 个保留；
  # 更旧的，只有每种产物在已保留的目录里都有一份才删。备份天天失败时，最后一份好备份因此不会被删光。
  # 当天无论有没有产物都占一个名额：磁盘写满、什么都写不进去时，照样能腾出最旧的一天。
  local phase="$1" days day index=0 last rc=0
  local kept=()
  days="$({ printf '%s\n' "${BACKUP_DAY}"; backup_days; } | sort -ru)"
  log info "rotate.start" "phase=${phase}" "total=$(printf '%s\n' "${days}" | grep -c .)" "keep=${BACKUP_KEEP_DAYS}"
  for day in ${days}; do
    index=$((index + 1))
    # 补跑很早的日期时，当天可能已在保留范围之外：不删刚写（或正要写）的目录。
    if [ "${index}" -le "${BACKUP_KEEP_DAYS}" ] || [ "${day}" = "${BACKUP_DAY}" ]; then
      kept+=("${day}")
      continue
    fi
    # 读不了的目录看不出里面有什么，不能当成空的删掉。
    if ! require_access "${BACKUP_DIR}/${day}"; then
      rc=1
      continue
    fi
    last="$(last_copy_of "${day}" "${kept[@]}")"
    if [ -n "${last}" ]; then
      log warning "rotate.kept" "dir=${BACKUP_DIR}/${day}" "last_copy_of=${last}"
      kept+=("${day}")
    elif rm -rf "${BACKUP_DIR:?}/${day}"; then
      log info "rotate.removed" "dir=${BACKUP_DIR}/${day}"
    else
      log error "rotate.remove_failed" "dir=${BACKUP_DIR}/${day}"
      rc=1
    fi
  done
  return "${rc}"
}

run_after_command() {
  # run_after_command <备份的退出码>：执行收尾命令。备份的结果此时已经定下并写好，这里怎么结束都不改它。
  # 不记命令本身：里面可能带着地址或凭据。
  local result=ok code=0 started limit="${BACKUP_AFTER_TIMEOUT_S:-3600}" pid=""
  local runner=()
  if [ -z "${BACKUP_AFTER_COMMAND:-}" ]; then return 0; fi
  if [ "$1" -ne 0 ]; then result=failed; fi
  if command -v timeout >/dev/null 2>&1; then
    runner=(timeout -k "${AFTER_KILL_GRACE_S}" "${limit}")
  else
    log warning "after.no_timeout" "reason=没有 timeout 命令（macOS 默认不带），收尾命令卡住时不会被终止"
  fi
  started="$(date +%s)"
  log info "after.start" "label=${LABEL}" "result=${result}" "timeout_s=${limit}"
  # 放到后台再等：前台跑的话，停容器的信号要等命令自己结束才轮得到处理。
  env -u RELAY_CODE_PEPPER "BACKUP_LABEL=${LABEL}" "BACKUP_RESULT=${result}" "BACKUP_RESULT_DIR=${DAY_DIR}" \
    ${runner[@]+"${runner[@]}"} bash -eo pipefail -c "${BACKUP_AFTER_COMMAND}" >&2 &
  pid=$!
  trap 'kill -TERM "${pid}" 2>/dev/null || true' HUP INT TERM
  wait "${pid}" || code=$?
  trap - HUP INT TERM
  if [ "${code}" -eq 0 ]; then
    log info "after.done" "label=${LABEL}" "seconds=$(($(date +%s) - started))"
    return 0
  fi
  log warning "after.failed" "label=${LABEL}" "exit_code=${code}" "seconds=$(($(date +%s) - started))" \
    "reason=收尾命令没有成功（124 是超时，143 是被终止）；备份本身不受影响"
}

cleanup() {
  # 清理期间再来的信号（连按 Ctrl-C、停容器）不能把清理打断。
  local rc="${1:-$?}"
  trap '' HUP INT TERM
  if [ -n "${TMP_DIR:-}" ] && [ -d "${TMP_DIR}" ]; then rm -rf "${TMP_DIR}"; fi
  # rmdir 只删得掉空目录：一个产物都没有时不留空壳。
  if [ -n "${DAY_DIR:-}" ] && rmdir "${DAY_DIR}" 2>/dev/null; then log warning "day.empty_removed" "dir=${DAY_DIR}"; fi
  # 命名备份是手动留的底，不能冒充每天的那次。
  if [ -z "${BACKUP_NAME}" ]; then write_status "${rc}" "${FAILURES}" "${SHRUNK}"; fi
}

count_failure() {
  FAILURES=$((FAILURES + 1))
}

run_items() {
  # 一项失败不影响其余项。
  if backup_db relay "${RELAY_DB_PATH}"; then
    backup_pepper || count_failure
  else
    count_failure
  fi
  backup_db squeeze "${SQUEEZE_DB_PATH}" || count_failure
  backup_db market "${MARKET_DB_PATH}" || count_failure
  backup_db chain "${CHAIN_DB_PATH}" || count_failure
  backup_blocks || count_failure
  local kind
  for kind in ${OPTIONAL_DBS}; do backup_optional "${kind}" || count_failure; done
}

prepare_dirs() {
  if ! mkdir -p "${DAY_DIR}"; then
    log error "backup.mkdir_failed" "dir=${DAY_DIR}"
    exit "${EXIT_FAILED}"
  fi
  if ! TMP_DIR="$(mktemp -d "${BACKUP_DIR}/.tmp.XXXXXX")"; then
    log error "backup.mktemp_failed" "dir=${BACKUP_DIR}"
    exit "${EXIT_FAILED}"
  fi
}

main() {
  local rc=0
  parse_args "$@"
  # 从这里起怎么结束都要留下结果：配置写错、目录写不了同样是「今天没有备份」。
  trap cleanup EXIT
  trap 'trap "" HUP INT TERM; exit "${EXIT_FAILED}"' HUP INT TERM
  validate_config
  DAY_DIR="${BACKUP_DIR}/${LABEL}"
  check_target
  log info "backup.start" "label=${LABEL}" "backup_dir=${BACKUP_DIR}" "keep_days=${BACKUP_KEEP_DAYS}"

  remove_stale_tmp "${BACKUP_DIR}" '.tmp.*'
  # 先轮转一次：盘满时连当天的目录都建不出来，要先腾出空间；备份完再轮转一次，把刚被取代的最后一份清掉。
  if [ -z "${BACKUP_NAME}" ]; then rotate before || count_failure; fi
  prepare_dirs
  run_items
  flush_disk
  if [ -z "${BACKUP_NAME}" ]; then rotate after || count_failure; fi

  if [ "${FAILURES}" -gt 0 ]; then
    rc="${EXIT_FAILED}"
    log error "backup.failed" "label=${LABEL}" "failures=${FAILURES}"
  else
    log info "backup.done" "label=${LABEL}" "dir=${DAY_DIR}"
  fi
  # 先清理、写好状态再跑收尾命令：它可能很久，期间被终止也不能让中继以为今天没有备份。
  trap - EXIT
  cleanup "${rc}"
  trap - HUP INT TERM
  run_after_command "${rc}"
  exit "${rc}"
}

main "$@"
