#!/usr/bin/env bash
# ops/backup.sh 里归档库可选备份（BACKUP_ARCHIVE）的黑盒测试：默认不备份、打开后每周一份、失败与配置错误。
# 不依赖 Docker，只需要 bash 与 sqlite3。用法：bash ops/tests/test_p4_backup.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p4-backup-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly ARCHIVE="relay_archive.db"

make_fixture() {
  # make_fixture <目录>：四个计算侧 / 中继库各一行数据，外加开着 WAL 的归档库。
  local root="$1" name
  mkdir -p "${root}/relay/blocks" "${root}/backups"
  # chain 库给另一分支的备份项用；本分支的脚本不认得这个变量，多传无害。
  for name in relay squeeze market chain; do
    sqlite3 "${root}/${name}.db" "CREATE TABLE t(v TEXT); INSERT INTO t VALUES('${name}');" >/dev/null
  done
  sqlite3 "${root}/${ARCHIVE}" \
    "PRAGMA journal_mode=WAL; CREATE TABLE t(v TEXT); INSERT INTO t VALUES('snapshot');" >/dev/null
}

run_backup() {
  # run_backup <根目录> <日期> [额外的 KEY=VALUE ...]；日志落到 <根目录>/log。
  local root="$1" day="$2"
  shift 2
  env -u BACKUP_ARCHIVE -u RELAY_ARCHIVE_DB_PATH \
    RELAY_DB_PATH="${root}/relay.db" SQUEEZE_DB_PATH="${root}/squeeze.db" \
    MARKET_DB_PATH="${root}/market.db" CHAIN_DB_PATH="${root}/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=5000 BACKUP_DATE="${day}" \
    "$@" bash "${OPS_DIR}/backup.sh" 2>"${root}/log"
}

run_with_archive() {
  # run_with_archive <根目录> <日期> [额外的 KEY=VALUE ...]
  local root="$1" day="$2"
  shift 2
  run_backup "${root}" "${day}" BACKUP_ARCHIVE=1 "RELAY_ARCHIVE_DB_PATH=${root}/${ARCHIVE}" "$@"
}

exit_code() {
  # exit_code <命令...>：打印命令的退出码，自己总是成功。
  local rc=0
  "$@" >/dev/null 2>&1 || rc=$?
  printf '%d' "${rc}"
}

# ---------------------------------------------------------------- 默认不备份
A="${WORK}/a"
make_fixture "${A}"
check "没有 BACKUP_ARCHIVE 时照常成功" run_backup "${A}" 2026-03-01
check_not "没有 BACKUP_ARCHIVE 时不产出归档库备份" test -e "${A}/backups/2026-03-01/${ARCHIVE}"
check "其余库不受影响" test -s "${A}/backups/2026-03-01/market.db"
for off in "" 0; do
  check "BACKUP_ARCHIVE='${off}' 等于关，也不要求归档库路径" run_backup "${A}" 2026-03-02 "BACKUP_ARCHIVE=${off}"
  check_not "BACKUP_ARCHIVE='${off}' 时不产出归档库备份" test -e "${A}/backups/2026-03-02/${ARCHIVE}"
done

# ---------------------------------------------------------------- 每周一份
check "打开后第一次就备份" run_with_archive "${A}" 2026-03-03
check "归档库备份内容可读" \
  test "$(sqlite3 "${A}/backups/2026-03-03/${ARCHIVE}" 'SELECT v FROM t;' 2>/dev/null || true)" = "snapshot"
for day in 2026-03-04 2026-03-09; do
  check "七天之内的 ${day} 成功" run_with_archive "${A}" "${day}"
  check_not "七天之内的 ${day} 不再备份归档库" test -e "${A}/backups/${day}/${ARCHIVE}"
done
check "跳过时日志写明上一份在哪天" sh -c "grep '\"event\":\"archive.skipped\"' '${A}/log' | grep -q '2026-03-03'"
check "满七天再备份一次" run_with_archive "${A}" 2026-03-10
check "满七天那天产出了归档库备份" test -s "${A}/backups/2026-03-10/${ARCHIVE}"

sqlite3 "${A}/${ARCHIVE}" "INSERT INTO t VALUES('later');"
check "备份当天重跑成功" run_with_archive "${A}" 2026-03-10
check "当天重跑覆盖成最新数据" \
  test "$(sqlite3 "${A}/backups/2026-03-10/${ARCHIVE}" 'SELECT count(*) FROM t;' 2>/dev/null || true)" = "2"
check "跨月、跨年也按七天算" run_with_archive "${A}" 2027-01-02
check "跨年那天产出了归档库备份" test -s "${A}/backups/2027-01-02/${ARCHIVE}"
check "跨年后第六天成功" run_with_archive "${A}" 2027-01-08
check_not "跨年后第六天不再备份" test -e "${A}/backups/2027-01-08/${ARCHIVE}"

# 保留天数小于七天时，上一份随目录被轮转掉：手里没有了就再备份，不会出现「一份都没有」。
B="${WORK}/b"
make_fixture "${B}"
for day in 2026-04-01 2026-04-02 2026-04-03; do run_with_archive "${B}" "${day}" BACKUP_KEEP_DAYS=2 >/dev/null; done
check "唯一一份被轮转掉之后，下一次补上" run_with_archive "${B}" 2026-04-04 BACKUP_KEEP_DAYS=2
check "补上的那份在" test -s "${B}/backups/2026-04-04/${ARCHIVE}"

# ---------------------------------------------------------------- 失败与配置错误
C="${WORK}/c"
make_fixture "${C}"
rm -f "${C}/${ARCHIVE}" "${C}/${ARCHIVE}-wal" "${C}/${ARCHIVE}-shm"
check "要求备份但归档库不存在：退出码 1" test "$(exit_code run_with_archive "${C}" 2026-05-01)" = "1"
check "归档库失败不影响其余项" test -s "${C}/backups/2026-05-01/relay.db"
check "日志指出是归档库" sh -c "grep '\"event\":\"db.missing\"' '${C}/log' | grep -q '\"name\":\"relay_archive\"'"

D="${WORK}/d"
make_fixture "${D}"
check "打开了却没给路径：配置错误（2）" test "$(exit_code run_backup "${D}" 2026-05-01 BACKUP_ARCHIVE=1)" = "2"
check "配置错误日志指出变量名" grep -q 'RELAY_ARCHIVE_DB_PATH' "${D}/log"
check "开关写了别的值：配置错误（2）" test "$(exit_code run_with_archive "${D}" 2026-05-01 BACKUP_ARCHIVE=yes)" = "2"
check "归档库路径含单引号：配置错误（2）" \
  test "$(exit_code run_with_archive "${D}" 2026-05-01 "RELAY_ARCHIVE_DB_PATH=${D}/a'b.db")" = "2"
check_not "配置错误时什么都没写" test -e "${D}/backups/2026-05-01"

finish
