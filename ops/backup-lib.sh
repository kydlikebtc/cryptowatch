# shellcheck shell=bash
# ops/backup.sh 与 ops/restore.sh 共用的函数；由它们 source，不单独执行。
# 引用方要先 set -euo pipefail，并在 source 之前设好 SERVICE（日志里的服务名）。
# 日志：每行一个 JSON 对象，写到标准错误。兼容 bash 3.2（macOS）与 GNU/BSD 工具。

readonly DATE_PATTERN='^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
# 命名备份（手动留底）的名字。以字母开头，所以不会与日期混淆，也不会是点开头的临时目录。
readonly NAME_PATTERN='^[a-z][A-Za-z0-9._-]{0,63}$'
# 可选备份的库：体量大，默认不备份，各有开关，打开后每七天一份。
readonly ARCHIVE_NAME="relay_archive" # 中继的快照归档
readonly RAW_NAME="market_raw"        # 行情服务的原始快照归档
readonly OPTIONAL_DBS="${ARCHIVE_NAME} ${RAW_NAME}"
# 一天的备份目录里可能出现的产物种类；轮转按种类判断「是不是最后一份」。
readonly ARTIFACT_KINDS="relay squeeze market chain blocks ${OPTIONAL_DBS} pepper"
readonly PEPPER_FILE="pepper.fingerprint"
# 数据卷与备份通常同盘：除了自己要写的，再给在线服务留 256 MiB。
readonly SPACE_RESERVE_BYTES=268435456
readonly STALE_TMP_MINUTES=720
readonly RUN_TOOL="docker compose -f ops/compose.yml --profile tools run --rm"
# 提示里给人照抄的命令：容器部署的要套一层 docker compose；本机的（ops/local-data.sh 会设 BACKUP_LOCAL=1）直接执行。
# shellcheck disable=SC2034 # 引用方用
if [ "${BACKUP_LOCAL:-0}" = 1 ]; then
  readonly IN_TOOL=""
  readonly RESTORE_COMMAND="ops/local-data.sh restore"
  readonly RESTORE_LISTED="${RESTORE_COMMAND}"
  readonly RESTORE_FORCED="RESTORE_FORCE=1 ops/local-data.sh restore"
  readonly STOP_COMMAND="make services-stop"
  readonly START_COMMAND="make services-start"
  readonly CONFIG_NAME=".env.dev"
  OWNER_UID="$(id -u)"
  readonly ROLLBACK_HINT="照 README「本机常驻：升级与休眠」的回滚切到旧代码再启动"
else
  readonly IN_TOOL="${RUN_TOOL} backup "
  readonly RESTORE_COMMAND="${IN_TOOL}restore.sh"
  readonly RESTORE_LISTED="restore.sh" # 清单末行：刚用过前面那一长串，不重复
  readonly RESTORE_FORCED="${RUN_TOOL} -e RESTORE_FORCE=1 backup restore.sh"
  readonly STOP_COMMAND="docker compose -f ops/compose.yml stop relay squeeze market chain"
  readonly START_COMMAND="docker compose -f ops/compose.yml up -d --no-build"
  readonly CONFIG_NAME="ops/.env"
  OWNER_UID=10001 # 容器里各服务的运行用户
  readonly ROLLBACK_HINT="接着做 README「更新版本」回滚的第 2 步"
fi
readonly OWNER_UID
# shellcheck disable=SC2034 # 引用方用
readonly EXIT_FAILED=1
readonly EXIT_CONFIG=2

json_escape() {
  # 转义反斜杠、双引号，并把换行与制表符压成空格，保证一行一个合法 JSON。
  # 绝大多数取值没有这些字符：直接原样输出，省掉每个字段三个子进程。
  case "$1" in
    *[\\\"$'\n\r\t']*) ;;
    *)
      printf '%s' "$1"
      return 0
      ;;
  esac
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

matches() {
  # matches <值> <正则>：整串匹配。不用 grep：它逐行看，值里夹一个换行就能混过去。
  local LC_ALL=C
  [[ "$1" =~ $2 ]]
}

optional_vars() {
  # optional_vars <可选库>：打印它的「开关变量名 路径变量名」。
  case "$1" in
    "${ARCHIVE_NAME}") printf 'BACKUP_ARCHIVE RELAY_ARCHIVE_DB_PATH' ;;
    "${RAW_NAME}") printf 'BACKUP_MARKET_RAW MARKET_RAW_DB_PATH' ;;
    *) return 1 ;;
  esac
}

is_optional() {
  optional_vars "$1" >/dev/null
}

optional_enabled() {
  # optional_enabled <可选库>：备份它的开关是不是打开了。
  local vars switch
  vars="$(optional_vars "$1")"
  switch="${vars% *}"
  [ "${!switch:-0}" = 1 ]
}

optional_path() {
  # optional_path <可选库>：打印它的库文件路径，没有配置则为空。
  local vars name
  vars="$(optional_vars "$1")"
  name="${vars#* }"
  printf '%s' "${!name:-}"
}

validate_common_config() {
  # 备份与恢复都要的变量与命令。
  local tool
  require_env RELAY_DB_PATH SQUEEZE_DB_PATH MARKET_DB_PATH CHAIN_DB_PATH RELAY_BLOCKS_DIR BACKUP_DIR \
    BACKUP_SQLITE_TIMEOUT_MS
  if ! matches "${BACKUP_SQLITE_TIMEOUT_MS}" '^[0-9]+$'; then
    die_config "BACKUP_SQLITE_TIMEOUT_MS 必须是非负整数，当前为 ${BACKUP_SQLITE_TIMEOUT_MS}"
  fi
  # 路径会被拼进 sqlite3 的点命令，单引号会破坏引用，直接拒绝。
  case "${RELAY_DB_PATH}${SQUEEZE_DB_PATH}${MARKET_DB_PATH}${CHAIN_DB_PATH}${RELAY_ARCHIVE_DB_PATH:-}${MARKET_RAW_DB_PATH:-}${BACKUP_DIR}" in
    *"'"*) die_config "路径中不允许出现单引号" ;;
  esac
  for tool in sqlite3 gzip tar; do
    if ! command -v "${tool}" >/dev/null 2>&1; then die_config "找不到 ${tool} 命令"; fi
  done
}

file_size() {
  wc -c <"$1" | tr -d '[:space:]'
}

read_err() {
  # 读命令的标准错误落盘文件，供日志用；文件不在时输出空。
  if [ -f "$1" ]; then cat "$1"; fi
}

fix_access_command() {
  # fix_access_command <路径>：打印修好权限的完整命令。只用单引号：日志是 JSON，双引号会带上反斜杠，照抄就坏了。
  local path="$1" caps="--user 0 --cap-add CHOWN"
  if [ -O "${path}" ]; then
    # 属主没错，缺的是权限位（如 0444）：改属主没有用，属主自己 chmod 就行。
    if [ -d "${path}" ]; then
      printf '%s' "${IN_TOOL}chmod -R u+rwX '${path}'"
    else
      printf '%s' "${IN_TOOL}sh -c 'chmod u+rw ${path}*'"
    fi
    return 0
  fi
  if [ -z "${IN_TOOL}" ]; then
    # 本机：多半是用 sudo 跑过一次，留下了属主是 root 的文件。
    printf '%s' "sudo chown -R ${OWNER_UID} '${path}'"
    return 0
  fi
  # 容器平时丢掉了全部能力，改属主要单独加回来。目录可能只有原属主进得去（备份目录就是 0700），
  # root 没有越过权限位的能力也不行，要再多加一项。
  if [ -d "${path}" ]; then
    printf '%s' "${RUN_TOOL} ${caps} --cap-add DAC_READ_SEARCH backup chown -R 10001:10001 '${path}'"
    return 0
  fi
  case "${path}" in "${BACKUP_DIR}"/*) caps="${caps} --cap-add DAC_READ_SEARCH" ;; esac
  printf '%s' "${RUN_TOOL} ${caps} backup sh -c 'chown 10001:10001 ${path}*'"
}

require_access() {
  # require_access <路径> [r|w|x]：不够权限时记日志并返回 1。r = 读得了（默认），w = 还要能写，x = 目录进得去就行。
  # 不先查这一步，读不了的东西会被当成「没有」或「损坏」。路径不存在不算，由调用方按缺失处理。
  local path="$1" need="${2:-r}" denied=""
  if [ ! -e "${path}" ]; then return 0; fi
  if [ -d "${path}" ] && [ ! -x "${path}" ]; then denied="进不去"; fi
  if [ "${need}" != x ] && [ ! -r "${path}" ]; then denied="${denied:-读不了}"; fi
  if [ "${need}" = w ] && [ ! -w "${path}" ]; then denied="${denied:-写不了}"; fi
  if [ -z "${denied}" ]; then return 0; fi
  log error "permission.denied" "path=${path}" "uid=$(id -u)" "denied=${denied}" \
    "hint=这是权限问题：属主应为 ${OWNER_UID}，且属主要能读写。改回来：$(fix_access_command "${path}")"
  return 1
}

is_shrunk() {
  # is_shrunk <目录> <种类>：备份时是否发现它比之前小很多（见 backup.sh 的 place_db）。
  [ -e "$1/$2.shrunk" ]
}

inspect_db() {
  # inspect_db <库文件>：完好时打印 ok；一张表都没有时打印 empty；否则打印 sqlite3 的原话。
  # 空库也能通过 integrity_check，但拿它当备份等于没有备份。
  local result tables
  result="$(sqlite3 "$1" 'PRAGMA integrity_check;' 2>&1 || true)"
  if [ "${result}" = ok ]; then
    tables="$(sqlite3 "$1" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';" 2>&1 || true)"
    if [ "${tables}" = 0 ]; then
      result="empty"
    elif ! matches "${tables}" '^[0-9]+$'; then
      result="${tables}"
    fi
  fi
  printf '%s' "${result}"
}

probe_db() {
  # probe_db <库>：以独占锁定模式读一次。成功时打印日志模式；失败时打印 sqlite3 的原话并返回 1。
  local out
  if out="$(sqlite3 "$1" ".timeout ${BACKUP_SQLITE_TIMEOUT_MS}" "PRAGMA locking_mode=EXCLUSIVE" "BEGIN EXCLUSIVE" \
    "SELECT count(*) FROM sqlite_master" "ROLLBACK" "PRAGMA journal_mode" 2>&1)"; then
    printf '%s' "${out##*$'\n'}"
    return 0
  fi
  printf '%s\n' "${out}" | grep -vx exclusive || true
  return 1
}

flush_disk() {
  # 改名只改目录项，数据可能还在内存里：不落盘就继续，断电后会得到名字对、内容空的文件。
  if ! sync; then log warning "disk.sync_failed" "reason=没能把数据刷到磁盘，继续执行"; fi
}

artifact_path() {
  # artifact_path <目录> <种类>：打印该产物的路径，没有（或是空文件）则返回 1。
  # 旧格式的库没有压缩（.db）；两种并存时新格式更新，排在前面。
  local dir="$1" kind="$2" file names
  case "${kind}" in
    blocks) names="blocks.tar.gz" ;;
    pepper) names="${PEPPER_FILE}" ;;
    *) names="${kind}.db.gz ${kind}.db" ;;
  esac
  for file in ${names}; do
    if [ -s "${dir}/${file}" ]; then
      printf '%s' "${dir}/${file}"
      return 0
    fi
  done
  return 1
}

backup_labels() {
  # backup_labels <正则>：备份根目录里名字匹配的子目录，倒序（日期即从新到旧）；根目录还不存在时输出空。
  local name
  { ls -1 "${BACKUP_DIR}" 2>/dev/null || true; } | { LC_ALL=C grep -E "$1" || true; } | LC_ALL=C sort -r \
    | while IFS= read -r name; do
      if [ -d "${BACKUP_DIR}/${name}" ]; then printf '%s\n' "${name}"; fi
    done
}

backup_days() {
  # 定时备份的日期。轮转、「最后一份」、归档间隔都只看它们，命名备份不参与。
  backup_labels "${DATE_PATTERN}"
}

contents_of() {
  # contents_of <日期或名字>：那份备份里有哪些产物，形如「relay.db.gz=1234」，空格相连；没有则输出空。
  local kind path note out=""
  for kind in ${ARTIFACT_KINDS}; do
    if path="$(artifact_path "${BACKUP_DIR}/$1" "${kind}")"; then
      note=""
      if is_shrunk "${BACKUP_DIR}/$1" "${kind}"; then note="（比之前小很多）"; fi
      out="${out:+${out} }$(basename "${path}")=$(file_size "${path}")${note}"
    fi
  done
  printf '%s' "${out}"
}

shrunk_against() {
  # shrunk_against <种类> <压缩后的字节数>：不到最近一份正常备份的一半时，打印那份的「日期 字节数」，否则输出空。
  # 只供 backup.sh 用（读它的 BACKUP_NAME、BACKUP_DAY、DAY_DIR）。带标记的不算正常：否则第二天就会拿缩水后的当基准，从此不再告警。
  local kind="$1" now="$2" day last file
  for day in $(backup_days); do
    file="${BACKUP_DIR}/${day}/${kind}.db.gz" # 旧格式没有压缩，大小不可比
    if [ -z "${BACKUP_NAME}" ] && [[ "${day}" > "${BACKUP_DAY}" ]]; then continue; fi
    if [ ! -s "${file}" ] || [ ! -r "${file}" ] || is_shrunk "${BACKUP_DIR}/${day}" "${kind}"; then continue; fi
    last="$(file_size "${file}")"
    if [ $((now * 2)) -lt "${last}" ]; then printf '%s %s' "${day}" "${last}"; fi
    return 0
  done
}

warn_shrunk() {
  # warn_shrunk <种类> <压缩后的字节数> <比较对象的「日期 字节数」>
  local kind="$1" bytes="$2" day="${3%% *}" last="${3##* }" hint
  if [ -n "${BACKUP_NAME}" ]; then
    hint="命名备份不做标记，也不影响轮转"
  elif [ "${day}" = "${BACKUP_DAY}" ]; then
    hint="当天早些时候的那份大小正常，没有用这次的替换它；要留下现在的样子，请另做一份命名备份"
  else
    hint="${day} 那份会一直保留。确认是正常变小的，执行这条认可新的大小：${IN_TOOL}rm -f '${DAY_DIR}/${kind}.shrunk'"
  fi
  log warning "db.shrunk" "name=${kind}" "bytes=${bytes}" "previous_day=${day}" "previous_bytes=${last}" \
    "reason=先查源库是不是被清空或换过" "hint=${hint}"
}

write_status() {
  # write_status <退出码> <失败的项数> <变小的库，空格相连>：把这次的结果写进 BACKUP_STATUS_PATH，没有设置就不写。
  # 只供 backup.sh 在退出时用；自己绝不失败，备份的退出码只由备份决定。上次成功的时刻从旧文件里接着抄。
  local path="${BACKUP_STATUS_PATH:-}" rc="$1" failures="$2" shrunk="" name now ok=true last tmp
  if [ -z "${path}" ]; then return 0; fi
  now="$(date +%s)000"
  last="${now}"
  if [ "${rc}" -ne 0 ]; then
    ok=false
    if [ "${failures}" -eq 0 ]; then failures=1; fi
    last="$(sed -nE 's/.*"last_ok_ms": ?([0-9]+).*/\1/p' "${path}" 2>/dev/null | head -n 1 || true)"
  fi
  for name in $3; do shrunk="${shrunk:+${shrunk},}\"${name}\""; done
  tmp="${path}.tmp.$$"
  # 先写临时文件再改名：中继随时可能来读，不能让它读到半截。
  if printf '{"finished_ms":%s,"ok":%s,"failures":%s,"shrunk":[%s],"last_ok_ms":%s}\n' \
    "${now}" "${ok}" "${failures}" "${shrunk}" "${last:-null}" 2>/dev/null >"${tmp}" \
    && mv -f "${tmp}" "${path}" 2>/dev/null; then
    log info "status.written" "path=${path}" "ok=${ok}" "failures=${failures}"
  else
    rm -f "${tmp}" 2>/dev/null || true
    log warning "status.write_failed" "path=${path}" "reason=备份本身不受影响，但中继看不到这次的结果"
  fi
}

print_labels() {
  # print_labels <标题> <没有产物时的写法，空 = 不列> <日期或名字...>：读不了的照样列出来并返回 1。
  local title="$1" blank="$2" label contents body="" rc=0
  shift 2
  for label in "$@"; do
    if require_access "${BACKUP_DIR}/${label}"; then
      contents="$(contents_of "${label}")"
      contents="${contents:-${blank}}"
    else
      contents="（读不了：权限不足）"
      rc=1
    fi
    if [ -n "${contents}" ]; then body="${body}${label}  ${contents}"$'\n'; fi
  done
  if [ -n "${body}" ]; then printf '%s\n%s' "${title}" "${body}"; fi
  return "${rc}"
}

list_backups() {
  # 供 restore.sh 不带参数时用：定时备份与命名备份分开列。有读不了的目录时返回 1。
  local days names rc=0
  if ! require_access "${BACKUP_DIR}"; then return 1; fi
  days="$(backup_days)"
  names="$(backup_labels "${NAME_PATTERN}")"
  if [ -z "${days}${names}" ]; then
    log warning "list.empty" "backup_dir=${BACKUP_DIR}"
    return 0
  fi
  # shellcheck disable=SC2086 # 名字里没有空白，按行拆开就是一个个参数
  print_labels "定时备份（文件名=字节数）：" "（空）" ${days} || rc=1
  # shellcheck disable=SC2086
  print_labels "命名备份（文件名=字节数）：" "" ${names} || rc=1
  printf '恢复：%s <日期或名字> [relay|squeeze|market|chain|blocks|%s …]\n' "${RESTORE_LISTED}" "${OPTIONAL_DBS// /|}"
  return "${rc}"
}

free_bytes() {
  # 目录所在文件系统的可用字节数；取不到时输出空。
  # 设备名与挂载点里可能有空格，不能按固定列号取：可用量总在「百分比」那一列的前面。
  df -Pk "$1" 2>/dev/null \
    | awk 'NR > 1 { for (i = 2; i <= NF; i++) if ($i ~ /^[0-9]+%$/) { printf "%.0f", $(i - 1) * 1024; exit } }' || true
}

has_space() {
  # has_space <不够时的事件名> <名称> <目录> <要写的字节数>：可用量扣掉预留还放得下才返回 0。
  local event="$1" name="$2" dir="$3" need=$(($4 + SPACE_RESERVE_BYTES)) free
  free="$(free_bytes "${dir}")"
  if [ -z "${free}" ]; then
    # 有的文件系统不报告容量；因此就不备份，比写满的风险更糟。
    log warning "space.unknown" "name=${name}" "dir=${dir}" "need_bytes=${need}"
    return 0
  fi
  if [ "${free}" -lt "${need}" ]; then
    log error "${event}" "name=${name}" "dir=${dir}" "need_bytes=${need}" "free_bytes=${free}" \
      "reserve_bytes=${SPACE_RESERVE_BYTES}"
    return 1
  fi
  log info "space.ok" "name=${name}" "dir=${dir}" "need_bytes=${need}" "free_bytes=${free}"
}

remove_stale_tmp() {
  # remove_stale_tmp <目录> <名字模式>：清掉被强杀或断电留下的临时目录。
  # 只清 12 小时以前的，免得误删并发的另一次运行；用 -mmin 是因为 -mtime 的取整方向在 GNU 与 BSD 上相反。
  local dir="$1" pattern="$2" path
  if [ ! -d "${dir}" ]; then return 0; fi
  find "${dir}" -maxdepth 1 -type d -name "${pattern}" -mmin "+${STALE_TMP_MINUTES}" 2>/dev/null \
    | while IFS= read -r path; do
      if rm -rf "${path}"; then
        log warning "tmp.stale_removed" "path=${path}"
      else
        log error "tmp.stale_remove_failed" "path=${path}"
      fi
    done
}

pepper_fingerprint() {
  # 只用来认出「换了胡椒」：胡椒是 256 位随机值，由 12 位指纹推不回去；域分隔串与任何订阅码都不会相同。
  # 从环境变量读，不放进命令行参数（同机用户能用 ps 看到）。
  python3 -I -c '
import hashlib, hmac, os
key = os.environb[b"RELAY_CODE_PEPPER"]
print(hmac.new(key, b"crypto-desk/backup/pepper-fingerprint/v1", hashlib.sha256).hexdigest()[:12])
'
}
