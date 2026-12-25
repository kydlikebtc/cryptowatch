#!/usr/bin/env bash
# ops/backup.sh 与 restore.sh 的 P6 部分：行情原始快照归档库的可选备份、备份之后的收尾命令、关库后留着的 -wal 与 -shm。
# 不依赖 Docker，只需要 bash、sqlite3 与 python3。用法：bash ops/tests/test_p6_backup.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p6-backup-test.XXXXXX")"
trap 'chmod -R u+rwX "${WORK}"; rm -rf "${WORK}"' EXIT
readonly RAW="market_raw.db"
readonly PEPPER_VALUE="test-only-0123456789abcdef0123456789abcdef"

make_fixture() {
  # make_fixture <目录>：四个库与两个归档库，各一行数据；原始快照归档库开着 WAL。
  local root="$1" name
  mkdir -p "${root}/relay/blocks" "${root}/backups"
  for name in relay squeeze market chain relay_archive market_raw; do
    sqlite3 "${root}/${name}.db" "CREATE TABLE t(v TEXT); INSERT INTO t VALUES('${name}');" >/dev/null
  done
  sqlite3 "${root}/${RAW}" "PRAGMA journal_mode=WAL;" >/dev/null
}

with_env() {
  # with_env <根目录> <脚本> [KEY=VALUE ...] [-- 传给脚本的参数]；日志落到 <根目录>/log，进程号写进 <根目录>/pid。
  local root="$1" script="$2" vars=()
  shift 2
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    vars+=("$1")
    shift
  done
  if [ "$#" -gt 0 ]; then shift; fi
  env -u BACKUP_ARCHIVE -u RELAY_ARCHIVE_DB_PATH -u BACKUP_MARKET_RAW -u MARKET_RAW_DB_PATH -u RELAY_CODE_PEPPER \
    -u BACKUP_STATUS_PATH -u BACKUP_AFTER_COMMAND -u BACKUP_AFTER_TIMEOUT_S -u BACKUP_DATE \
    RELAY_DB_PATH="${root}/relay.db" SQUEEZE_DB_PATH="${root}/squeeze.db" \
    MARKET_DB_PATH="${root}/market.db" CHAIN_DB_PATH="${root}/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=5000 ${vars[@]+"${vars[@]}"} \
    bash -c 'echo $$ >"$0/pid"; exec bash "$@"' "${root}" "${OPS_DIR}/${script}" "$@" >"${root}/out" 2>"${root}/log"
}

run_backup() {
  # run_backup <根目录> <日期> [KEY=VALUE ...] [-- 备份的名字]
  local root="$1" day="$2"
  shift 2
  with_env "${root}" backup.sh "BACKUP_DATE=${day}" "$@"
}

run_raw() {
  # run_raw <根目录> <日期> [KEY=VALUE ...] [-- 备份的名字]：打开原始快照归档库的备份。
  local root="$1" day="$2"
  shift 2
  run_backup "${root}" "${day}" BACKUP_MARKET_RAW=1 "MARKET_RAW_DB_PATH=${root}/${RAW}" "$@"
}

exit_code() {
  # exit_code <命令...>：打印命令的退出码，自己总是成功。
  local rc=0
  "$@" >/dev/null 2>&1 || rc=$?
  printf '%d' "${rc}"
}

logged() {
  # logged <根目录> <事件> [片段 ...]：日志里有一行同时含该事件与全部片段。
  local lines piece
  lines="$(grep "\"event\":\"$2\"" "$1/log")" || return 1
  shift 2
  for piece in "$@"; do lines="$(printf '%s\n' "${lines}" | grep -F -- "${piece}")" || return 1; done
}

# ---------------------------------------------------------------- 原始快照归档库：默认不备份，打开后每七天一份
A="${WORK}/a"
make_fixture "${A}"
check "没打开时照常成功，也不要求库路径" run_backup "${A}" 2026-03-01
check_not "没打开时不产出" test -e "${A}/backups/2026-03-01/${RAW}.gz"
check "打开后第一次就备份" run_raw "${A}" 2026-03-03
check "内容可读" sh -c "gzip -dc '${A}/backups/2026-03-03/${RAW}.gz' >'${A}/copy.db' && test \"\$(sqlite3 '${A}/copy.db' 'SELECT v FROM t;')\" = market_raw"
check "七天之内成功" run_raw "${A}" 2026-03-09
check_not "七天之内不再备份" test -e "${A}/backups/2026-03-09/${RAW}.gz"
check "跳过时日志写明是哪个库、上一份在哪天" logged "${A}" archive.skipped '"name":"market_raw"' 2026-03-03
check "满七天再备份一次" run_raw "${A}" 2026-03-10
check "满七天那天产出了备份" test -s "${A}/backups/2026-03-10/${RAW}.gz"
check "命名备份每次都带" run_raw "${A}" 2026-03-11 -- before-upgrade
check "命名备份里有它" test -s "${A}/backups/before-upgrade/${RAW}.gz"

# 两个可选库各算各的七天。
B="${WORK}/b"
make_fixture "${B}"
run_raw "${B}" 2026-04-01
check "只有一个到期时，另一个照样按自己的间隔备份" \
  run_raw "${B}" 2026-04-03 BACKUP_ARCHIVE=1 "RELAY_ARCHIVE_DB_PATH=${B}/relay_archive.db"
check "没到期的不备份、没备份过的备份" \
  sh -c "test ! -e '${B}/backups/2026-04-03/${RAW}.gz' && test -s '${B}/backups/2026-04-03/relay_archive.db.gz'"
for day in 04 05 06; do run_raw "${B}" "2026-04-${day}" BACKUP_KEEP_DAYS=2; done
check "唯一一份超出保留天数也不删" test -s "${B}/backups/2026-04-01/${RAW}.gz"
run_backup "${B}" 2026-04-07 BACKUP_KEEP_DAYS=2
check_not "关掉之后，旧的那份照常轮转" test -d "${B}/backups/2026-04-01"

# ---------------------------------------------------------------- 服务停着、库旁边留着 -wal 与 -shm
# 行情与链上服务关库时留下这两个文件，对方才能从只读挂载里打开；备份与恢复都不能弄丢它们里面的数据。
keep_wal() {
  # keep_wal <库> <SQL> [收尾的 SQL]：像服务那样写完就关，两个附属文件都留下。
  sqlite3 "$1" ".dbconfig no_ckpt_on_close on" "PRAGMA journal_mode=WAL" "$2" "${3:-SELECT 1}" >/dev/null
}

side_files() {
  # side_files <库>：旁边有哪些附属文件，空格相连。
  local ext out=""
  for ext in -wal -shm -journal; do
    if [ -e "$1${ext}" ]; then out="${out:+${out} }${ext}"; fi
  done
  printf '%s' "${out}"
}

read_only_rows() {
  # read_only_rows <库>：把所在目录改成只读再打开（等同于只读挂载），打印行数；读不了就是报错的原话。
  local out
  chmod a-w "$1"* "$(dirname "$1")"
  out="$(sqlite3 "file:$1?mode=ro" "SELECT count(*) FROM t;" 2>&1 || true)"
  chmod u+w "$(dirname "$1")" "$1"*
  printf '%s' "${out}"
}

K="${WORK}/k"
make_fixture "${K}"
mkdir "${K}/market" "${K}/chain"
mv "${K}/market.db" "${K}/market/market.db"
mv "${K}/chain.db" "${K}/chain/chain.db"
K_PATHS=("MARKET_DB_PATH=${K}/market/market.db" "CHAIN_DB_PATH=${K}/chain/chain.db")
keep_wal "${K}/market/market.db" "INSERT INTO t VALUES('只在 -wal 里');"
keep_wal "${K}/chain/chain.db" "INSERT INTO t VALUES('已经合并');" "PRAGMA wal_checkpoint(TRUNCATE)"
check "前提：一个库的 -wal 里有数据，另一个是空的" \
  sh -c "test -s '${K}/market/market.db-wal' && test -e '${K}/chain/chain.db-wal' && ! test -s '${K}/chain/chain.db-wal'"
check "备份成功" run_backup "${K}" 2026-07-01 "${K_PATHS[@]}"
for name in market chain; do
  gzip -dc "${K}/backups/2026-07-01/${name}.db.gz" >"${K}/${name}.copy"
  check "${name}：两行都进了备份" same "$(sqlite3 "${K}/${name}.copy" 'SELECT count(*) FROM t;')" 2
  check "${name}：备份之后附属文件还在" same "$(side_files "${K}/${name}/${name}.db")" "-wal -shm"
  if [ "$(id -u)" -ne 0 ]; then
    check "${name}：只读目录里照样打得开" same "$(read_only_rows "${K}/${name}/${name}.db")" 2
  fi
done
check "没有附属文件的库，备份之后也不会多出来" test -z "$(side_files "${K}/relay.db")"

keep_wal "${K}/market/market.db" "INSERT INTO t VALUES('备份之后写的');"
check "恢复：留着附属文件不算服务还在用" with_env "${K}" restore.sh "${K_PATHS[@]}" -- 2026-07-01 market chain
check "日志写明是空闲的" logged "${K}" restore.idle '"name":"market"'
check "恢复出来的是备份时的内容，旧的 -wal 没有被回放进去" same "$(sqlite3 "${K}/market/market.db" 'SELECT count(*) FROM t;')" 2
saved="$(find "${K}/market" -name 'market.db.before-restore-*Z')"
check "换下来的旧库数据完整" same "$(sqlite3 "${saved:-/nonexistent}" 'SELECT count(*) FROM t;' 2>&1)" 3

# ---------------------------------------------------------------- 恢复
C="${WORK}/c"
make_fixture "${C}"
run_raw "${C}" 2026-05-01
check "列表里看得到它" with_env "${C}" restore.sh "MARKET_RAW_DB_PATH=${C}/${RAW}"
check "列表写了大小，也写了可以点名恢复" sh -c "grep -q '${RAW}.gz=[0-9]' '${C}/out' && grep -q '|market_raw ' '${C}/out'"
sqlite3 "${C}/${RAW}" "DELETE FROM t;" >/dev/null
sqlite3 "${C}/market.db" "INSERT INTO t VALUES('later');" >/dev/null
check "点名恢复成功" with_env "${C}" restore.sh "MARKET_RAW_DB_PATH=${C}/${RAW}" -- 2026-05-01 market_raw
check "数据回来了" test "$(sqlite3 "${C}/${RAW}" 'SELECT v FROM t;')" = market_raw
check "没点名的库不动" test "$(sqlite3 "${C}/market.db" 'SELECT count(*) FROM t;')" = 2
sqlite3 "${C}/${RAW}" "DELETE FROM t;" >/dev/null
check "不点名时恢复成功" with_env "${C}" restore.sh "MARKET_RAW_DB_PATH=${C}/${RAW}" -- 2026-05-01
check "不点名时不碰它" test "$(sqlite3 "${C}/${RAW}" 'SELECT count(*) FROM t;')" = 0
check "点名却没给库路径：配置错误（2）" test "$(exit_code with_env "${C}" restore.sh -- 2026-05-01 market_raw)" = 2
check "日志指出变量名" logged "${C}" config.invalid MARKET_RAW_DB_PATH

# ---------------------------------------------------------------- 失败与配置错误
D="${WORK}/d"
make_fixture "${D}"
check "打开了却没给路径：2" test "$(exit_code run_backup "${D}" 2026-05-01 BACKUP_MARKET_RAW=1)" = 2
check "日志指出缺的变量" logged "${D}" config.invalid MARKET_RAW_DB_PATH
check "开关写了别的值：2" test "$(exit_code run_raw "${D}" 2026-05-01 BACKUP_MARKET_RAW=yes)" = 2
check "日志指出是哪个开关" logged "${D}" config.invalid BACKUP_MARKET_RAW
check "路径含单引号：2" test "$(exit_code run_raw "${D}" 2026-05-01 "MARKET_RAW_DB_PATH=${D}/a'b.db")" = 2
for bad in 0 -5 1h; do
  check "收尾命令的时限写成 ${bad}：2" test "$(exit_code run_backup "${D}" 2026-05-01 "BACKUP_AFTER_TIMEOUT_S=${bad}")" = 2
done
check_not "配置错误时什么都没写" test -e "${D}/backups/2026-05-01"
rm -f "${D}/${RAW}"*
check "库不存在：退出码 1，其余照常" test "$(exit_code run_raw "${D}" 2026-05-01)" = 1
check "其余库备份了" test -s "${D}/backups/2026-05-01/market.db.gz"

# ---------------------------------------------------------------- 收尾命令
H="${WORK}/h"
make_fixture "${H}"
SEEN="${H}/seen"
# shellcheck disable=SC2016 # 这些变量由收尾命令自己展开
RECORD='printf "%s|%s|%s|%s|%s\n" "$BACKUP_RESULT" "$BACKUP_LABEL" "$BACKUP_RESULT_DIR" "$(ls "$BACKUP_RESULT_DIR" | wc -l | tr -d " ")" "${RELAY_CODE_PEPPER-没有}" >"$SEEN"; cp "$BACKUP_STATUS_PATH" "$SEEN.status"; ls -A "$BACKUP_DIR" >"$SEEN.dirs"'
hooked() {
  # hooked <日期> <收尾命令> [KEY=VALUE ...] [-- 备份的名字]
  local day="$1" command="$2"
  shift 2
  rm -f "${SEEN}"*
  run_backup "${H}" "${day}" "SEEN=${SEEN}" "BACKUP_STATUS_PATH=${H}/relay/backup.status.json" "BACKUP_AFTER_COMMAND=${command}" "$@"
}
run_backup "${H}" 2026-06-01
check_not "没设收尾命令时日志里一句都不提" grep -q '"event":"after' "${H}/log"
check "成功后执行收尾命令" hooked 2026-06-01 "${RECORD}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
check "拿得到结果、日期、目录；产物已经齐了；拿不到胡椒" \
  test "$(cat "${SEEN}")" = "ok|2026-06-01|${H}/backups/2026-06-01|5|没有"
check "执行时状态文件已经写好" grep -q '"ok": *true' "${SEEN}.status"
check "执行时没有残留的临时目录" test "$(cat "${SEEN}.dirs")" = "2026-06-01"
check "日志有开始与结束" sh -c "grep -q after.start '${H}/log' && grep -q after.done '${H}/log'"
check "命名备份也执行，给的是它的名字" hooked 2026-06-01 "${RECORD}" -- by-hand
check "目录是命名备份的目录" grep -q "^ok|by-hand|${H}/backups/by-hand|" "${SEEN}"

check "收尾命令失败：备份仍是成功（0）" hooked 2026-06-02 'echo secret-in-command >/dev/null; exit 7'
check "记一条告警，带退出码" logged "${H}" after.failed '"level":"warning"' '"exit_code":"7"'
check_not "日志里没有命令的内容" grep -q secret-in-command "${H}/log"
check "失败不改状态文件里的结果" grep -q '"ok": *true' "${H}/relay/backup.status.json"
check "中间一步失败就停，不会被后一步盖过去" hooked 2026-06-02 "false; touch '${SEEN}'"
check_not "后一步没有执行" test -e "${SEEN}"
check "管道里前一段失败也算失败" hooked 2026-06-02 'false | cat'
check "管道失败有告警" logged "${H}" after.failed
check "命令不存在：备份仍是成功" hooked 2026-06-02 'no-such-command-p6'
check "命令的输出进日志" hooked 2026-06-02 'echo to-stdout; echo to-stderr >&2'
check "两路输出都在" sh -c "grep -q to-stdout '${H}/log' && grep -q to-stderr '${H}/log'"

if command -v timeout >/dev/null 2>&1; then
  started="$(date +%s)"
  check "卡住的命令到时终止，备份仍是成功" hooked 2026-06-03 "sleep 30; touch '${SEEN}'" BACKUP_AFTER_TIMEOUT_S=1
  check "确实没等到它自己结束" test "$(($(date +%s) - started))" -lt 20
  check "告警里的退出码是 124" logged "${H}" after.failed '"exit_code":"124"'
fi
mkdir -p "${WORK}/bin"
for tool in bash env date sqlite3 gzip tar python3 dirname basename mktemp mkdir rm rmdir mv cp ls find sort wc tr sed grep cat df awk stat du cksum cmp head tail tee touch chmod sleep id kill cut; do
  path="$(command -v "${tool}" || true)"
  if [ -n "${path}" ] && [ "${path#/}" != "${path}" ]; then ln -s "${path}" "${WORK}/bin/${tool}"; fi
done
check "没有 timeout 命令时照样执行" hooked 2026-06-03 "touch '${SEEN}'" "PATH=${WORK}/bin"
check "并告警说明不会被终止" sh -c "test -e '${SEEN}' && grep -q after.no_timeout '${H}/log'"

mv "${H}/chain.db" "${H}/chain.away"
check "备份有一项失败：退出码仍是 1" test "$(exit_code hooked 2026-06-04 "${RECORD}")" = 1
check "收尾命令照样执行，且知道是失败" grep -q '^failed|2026-06-04|' "${SEEN}"
mv "${H}/chain.away" "${H}/chain.db"
check "配置错误：2" test "$(exit_code hooked 2026-06-05 "${RECORD}" BACKUP_KEEP_DAYS=x)" = 2
check_not "配置错误时不执行收尾命令" test -e "${SEEN}"

# 收尾途中停容器：命令跟着结束，备份的结果不变。
hooked 2026-06-06 "touch '${SEEN}'; sleep 30; touch '${SEEN}.late'" &
waiter=$!
for _ in $(seq 100); do
  if [ -e "${SEEN}" ]; then break; fi
  sleep 0.1
done
started="$(date +%s)"
kill -TERM "$(cat "${H}/pid")"
rc=0
wait "${waiter}" || rc=$?
check "收到停止信号很快结束" test "$(($(date +%s) - started))" -lt 20
check "备份已经成功，退出码仍是 0" test "${rc}" = 0
check "告警说明收尾命令没做完" logged "${H}" after.failed
check "当天的备份完好" gzip -t "${H}/backups/2026-06-06/market.db.gz"

finish
