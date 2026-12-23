#!/usr/bin/env bash
# ops/backup.sh 的黑盒测试：不依赖 Docker，只需要 bash 与 sqlite3。
# 用法：bash ops/tests/test_backup.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_SH="${SCRIPT_DIR}/../backup.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/backup-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

passed=0
failed=0

ok() {
  passed=$((passed + 1))
  printf 'ok   - %s\n' "$1"
}

fail() {
  failed=$((failed + 1))
  printf 'FAIL - %s\n' "$1"
}

check() {
  # check <描述> <命令...>：命令成功记通过，否则记失败。
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then ok "${desc}"; else fail "${desc}"; fi
}

check_not() {
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then fail "${desc}"; else ok "${desc}"; fi
}

make_fixture() {
  # make_fixture <目录>：造四个带数据的库（relay、market 与 chain 库开 WAL）和两个块文件。
  local root="$1"
  mkdir -p "${root}/relay/blocks" "${root}/squeeze" "${root}/market" "${root}/chain" "${root}/backups"
  sqlite3 "${root}/relay/relay.db" \
    "PRAGMA journal_mode=WAL; CREATE TABLE t(v TEXT); INSERT INTO t VALUES('relay-row');" >/dev/null
  sqlite3 "${root}/squeeze/squeeze.db" \
    "CREATE TABLE t(v TEXT); INSERT INTO t VALUES('squeeze-row');" >/dev/null
  sqlite3 "${root}/market/market.db" \
    "PRAGMA journal_mode=WAL; CREATE TABLE t(v TEXT); INSERT INTO t VALUES('market-row');" >/dev/null
  sqlite3 "${root}/chain/chain.db" \
    "PRAGMA journal_mode=WAL; CREATE TABLE t(v TEXT); INSERT INTO t VALUES('chain-row');" >/dev/null
  printf '{"block":"squeeze"}' >"${root}/relay/blocks/squeeze.json"
  printf '{"block":"core"}' >"${root}/relay/blocks/core.json"
}

run_backup() {
  # run_backup <根目录> <日期> [额外的 KEY=VALUE ...]；日志落到 <根目录>/log。
  local root="$1" day="$2"
  shift 2
  env RELAY_DB_PATH="${root}/relay/relay.db" \
    SQUEEZE_DB_PATH="${root}/squeeze/squeeze.db" \
    MARKET_DB_PATH="${root}/market/market.db" \
    CHAIN_DB_PATH="${root}/chain/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" \
    BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=3 \
    BACKUP_SQLITE_TIMEOUT_MS=5000 \
    BACKUP_DATE="${day}" \
    "$@" bash "${BACKUP_SH}" 2>"${root}/log"
}

# ---------------------------------------------------------------- 正常路径
A="${WORK}/a"
make_fixture "${A}"
check "正常备份退出码为 0" run_backup "${A}" 2026-01-05
DAY="${A}/backups/2026-01-05"
check "生成 relay.db" test -s "${DAY}/relay.db"
check "生成 squeeze.db" test -s "${DAY}/squeeze.db"
check "生成 market.db" test -s "${DAY}/market.db"
check "生成 blocks.tar.gz" test -s "${DAY}/blocks.tar.gz"
check "relay 备份内容可读" test "$(sqlite3 "${DAY}/relay.db" 'SELECT v FROM t;')" = "relay-row"
check "squeeze 备份内容可读" test "$(sqlite3 "${DAY}/squeeze.db" 'SELECT v FROM t;')" = "squeeze-row"
check "market 备份内容可读" test "$(sqlite3 "${DAY}/market.db" 'SELECT v FROM t;')" = "market-row"
check "market 备份通过完整性校验" test "$(sqlite3 "${DAY}/market.db" 'PRAGMA integrity_check;')" = "ok"
check "日志记录了 market 库备份完成" sh -c "grep '\"event\":\"db.done\"' '${A}/log' | grep -q '\"name\":\"market\"'"
check "生成 chain.db" test -s "${DAY}/chain.db"
check "chain 备份内容可读" test "$(sqlite3 "${DAY}/chain.db" 'SELECT v FROM t;')" = "chain-row"
check "chain 备份通过完整性校验" test "$(sqlite3 "${DAY}/chain.db" 'PRAGMA integrity_check;')" = "ok"
check "日志记录了 chain 库备份完成" sh -c "grep '\"event\":\"db.done\"' '${A}/log' | grep -q '\"name\":\"chain\"'"
check "块归档包含 squeeze.json" sh -c "tar -tzf '${DAY}/blocks.tar.gz' | grep -q 'squeeze.json'"
check "块归档包含 core.json" sh -c "tar -tzf '${DAY}/blocks.tar.gz' | grep -q 'core.json'"
check "日志含完成事件" grep -q '"event":"backup.done"' "${A}/log"
check "日志每行都是 JSON 对象" sh -c "! grep -v '^{.*}\$' '${A}/log' | grep -q ."
check "不残留临时目录" sh -c "! ls -A '${A}/backups' | grep -q '^\.tmp'"

# 同一天重跑：覆盖为最新数据，不报错。
sqlite3 "${A}/relay/relay.db" "INSERT INTO t VALUES('second');"
check "同日重跑退出码为 0" run_backup "${A}" 2026-01-05
check "同日重跑后备份含新行" test "$(sqlite3 "${DAY}/relay.db" 'SELECT count(*) FROM t;')" = "2"

# ---------------------------------------------------------------- 轮转
for d in 2026-01-06 2026-01-07 2026-01-08; do
  run_backup "${A}" "${d}" >/dev/null
done
mkdir -p "${A}/backups/keep-me"
check_not "超出保留天数的最旧目录被删除" test -d "${A}/backups/2026-01-05"
check "保留最近 3 天（06）" test -d "${A}/backups/2026-01-06"
check "保留最近 3 天（08）" test -d "${A}/backups/2026-01-08"
run_backup "${A}" 2026-01-09 >/dev/null
check "非日期命名的目录不会被轮转删除" test -d "${A}/backups/keep-me"
check "日志记录了轮转删除" grep -q '"event":"rotate.removed"' "${A}/log"

# ---------------------------------------------------------------- 失败路径
B="${WORK}/b"
make_fixture "${B}"
rm "${B}/squeeze/squeeze.db"
check_not "缺少一个库时退出码非 0" run_backup "${B}" 2026-02-01
check "缺库时另一个库仍然备份" test -s "${B}/backups/2026-02-01/relay.db"
check "缺 squeeze 库时 market 库仍然备份" test -s "${B}/backups/2026-02-01/market.db"
check "缺库时记录错误日志" grep -q '"level":"error"' "${B}/log"

# market 服务还没写过库（例如 P0 升级到 P1 后尚未启动）：按缺库处理，其余项照常备份。
F="${WORK}/f"
make_fixture "${F}"
rm -f "${F}/market/market.db" "${F}/market/market.db-wal" "${F}/market/market.db-shm"
check_not "缺少 market 库时退出码非 0" run_backup "${F}" 2026-02-01
check "缺 market 库时 relay 库仍然备份" test -s "${F}/backups/2026-02-01/relay.db"
check "缺 market 库时 squeeze 库仍然备份" test -s "${F}/backups/2026-02-01/squeeze.db"
check "缺 market 库时块文件仍然备份" test -s "${F}/backups/2026-02-01/blocks.tar.gz"
check "缺 market 库时日志指出是哪个库" sh -c "grep '\"event\":\"db.missing\"' '${F}/log' | grep -q '\"name\":\"market\"'"

# 链上服务还没写过库（例如 P2 升级到 P3 后尚未启动）：同样按缺库处理，其余项照常备份。
H="${WORK}/h"
make_fixture "${H}"
rm -f "${H}/chain/chain.db" "${H}/chain/chain.db-wal" "${H}/chain/chain.db-shm"
check_not "缺少 chain 库时退出码非 0" run_backup "${H}" 2026-02-01
check "缺 chain 库时 relay 库仍然备份" test -s "${H}/backups/2026-02-01/relay.db"
check "缺 chain 库时 market 库仍然备份" test -s "${H}/backups/2026-02-01/market.db"
check "缺 chain 库时块文件仍然备份" test -s "${H}/backups/2026-02-01/blocks.tar.gz"
check "缺 chain 库时日志指出是哪个库" sh -c "grep '\"event\":\"db.missing\"' '${H}/log' | grep -q '\"name\":\"chain\"'"

C="${WORK}/c"
make_fixture "${C}"
rm -rf "${C}/relay/blocks"
check "块目录不存在时只告警、退出码为 0" run_backup "${C}" 2026-02-01
check "块目录不存在时记录告警" grep -q '"event":"blocks.missing"' "${C}/log"

D="${WORK}/d"
make_fixture "${D}"
check_not "缺少必填变量时退出码非 0" env BACKUP_DIR="${D}/backups" bash "${BACKUP_SH}"
G_RC=0
env RELAY_DB_PATH="${D}/relay/relay.db" SQUEEZE_DB_PATH="${D}/squeeze/squeeze.db" \
  RELAY_BLOCKS_DIR="${D}/relay/blocks" BACKUP_DIR="${D}/backups" BACKUP_KEEP_DAYS=3 \
  BACKUP_SQLITE_TIMEOUT_MS=5000 bash "${BACKUP_SH}" 2>"${D}/log" || G_RC=$?
check "只缺 MARKET_DB_PATH 时按配置错误退出（2）" test "${G_RC}" -eq 2
check "配置错误日志指出 MARKET_DB_PATH" grep -q 'MARKET_DB_PATH' "${D}/log"
G_RC=0
env RELAY_DB_PATH="${D}/relay/relay.db" SQUEEZE_DB_PATH="${D}/squeeze/squeeze.db" \
  MARKET_DB_PATH="${D}/market/market.db" RELAY_BLOCKS_DIR="${D}/relay/blocks" BACKUP_DIR="${D}/backups" \
  BACKUP_KEEP_DAYS=3 BACKUP_SQLITE_TIMEOUT_MS=5000 bash "${BACKUP_SH}" 2>"${D}/log" || G_RC=$?
check "只缺 CHAIN_DB_PATH 时按配置错误退出（2）" test "${G_RC}" -eq 2
check "配置错误日志指出 CHAIN_DB_PATH" grep -q 'CHAIN_DB_PATH' "${D}/log"
check_not "chain 库路径含单引号时拒绝执行" run_backup "${D}" 2026-02-01 CHAIN_DB_PATH="${D}/cha'in.db"
check_not "market 库路径含单引号时拒绝执行" run_backup "${D}" 2026-02-01 MARKET_DB_PATH="${D}/mar'ket.db"
check_not "保留天数非正整数时退出码非 0" run_backup "${D}" 2026-02-01 BACKUP_KEEP_DAYS=0
check_not "日期格式非法时退出码非 0" run_backup "${D}" 20260201

E="${WORK}/e"
make_fixture "${E}"
printf 'not a database, just garbage bytes long enough to matter' >"${E}/relay/relay.db"
rm -f "${E}/relay/relay.db-wal" "${E}/relay/relay.db-shm"
check_not "源库损坏时退出码非 0" run_backup "${E}" 2026-02-01
check_not "源库损坏时不留下坏备份" test -e "${E}/backups/2026-02-01/relay.db"

# ---------------------------------------------------------------- 备份期间一直有写入
# 链上服务每隔几秒落一次库。逐段拷贝时只要别的进程提交过，SQLite 就会从头再拷：
# 库大到「拷一遍的时间」超过写入间隔后，不固定快照的备份永远结束不了。
readonly BUSY_LIMIT_S=10
W="${WORK}/w"
make_fixture "${W}"
sqlite3 "${W}/chain/chain.db" "CREATE TABLE big(b BLOB); CREATE TABLE ticks(n INTEGER);
  WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 80000)
  INSERT INTO big SELECT randomblob(1000) FROM c;" >/dev/null
# 写方是同一个常驻进程，不停地逐条提交，远快于拷完一遍所需的时间。
inserts="$(for _ in 1 2 3 4 5 6 7 8 9 10; do printf 'INSERT INTO ticks VALUES(1);\n'; done)"
(while [ ! -e "${W}/stop" ]; do
  printf '%s\n' "${inserts}"
done | sqlite3 -cmd ".timeout 5000" "${W}/chain/chain.db" >/dev/null 2>&1) &
writer=$!
sleep 0.3
run_backup "${W}" 2026-02-01 &
backup=$!
waited=0
while kill -0 "${backup}" 2>/dev/null && [ "${waited}" -lt $((BUSY_LIMIT_S * 5)) ]; do
  sleep 0.2
  waited=$((waited + 1))
done
if kill -0 "${backup}" 2>/dev/null; then
  # 超时：连同它起的 sqlite3 一起停掉，免得在后台一直拷。
  pkill -P "${backup}" 2>/dev/null || true
  kill "${backup}" 2>/dev/null || true
fi
busy_rc=0
wait "${backup}" 2>/dev/null || busy_rc=$?
: >"${W}/stop"
wait "${writer}" 2>/dev/null || true
check "写方一直在提交时备份仍能在 ${BUSY_LIMIT_S} 秒内完成" test "${busy_rc}" -eq 0
check "写入期间的备份通过完整性校验" \
  test "$(sqlite3 "${W}/backups/2026-02-01/chain.db" 'PRAGMA integrity_check;' 2>&1)" = "ok"
check "写入期间的备份内容完整" \
  test "$(sqlite3 "${W}/backups/2026-02-01/chain.db" 'SELECT count(*) FROM big;' 2>&1)" = "80000"
check "测试期间写方确实提交过" \
  test "$(sqlite3 "${W}/chain/chain.db" 'SELECT count(*) > 10 FROM ticks;' 2>&1)" = "1"

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
