#!/usr/bin/env bash
# ops/backup.sh 的黑盒测试：不依赖 Docker，只需要 bash、sqlite3 与 python3。
# 用法：bash ops/tests/test_backup.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
BACKUP_SH="${OPS_DIR}/backup.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/backup-test.XXXXXX")"
trap 'chmod -R u+rwx "${WORK}"; rm -rf "${WORK}"' EXIT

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

query() {
  # query <备份产物 .db.gz> <SQL>：解压到临时文件再查，不动备份本身。
  rm -f "${WORK}/query.db"*
  gzip -dc "$1" 2>/dev/null >"${WORK}/query.db" && sqlite3 "${WORK}/query.db" "$2" 2>&1
}

logged() {
  # logged <日志文件> <事件> [片段 ...]：有一行同时含该事件与全部片段。
  local lines piece
  lines="$(grep "\"event\":\"$2\"" "$1")" || return 1
  shift 2
  for piece in "$@"; do lines="$(printf '%s\n' "${lines}" | grep -F -- "${piece}")" || return 1; done
}

log_value() {
  # log_value <日志文件> <事件> <库名> <字段>：取该库这条日志里某个字段的值。
  grep "\"event\":\"$2\"" "$1" | grep "\"name\":\"$3\"" | head -n 1 | sed -e "s/.*\"$4\":\"//" -e 's/".*//'
}

fake_df_kb() {
  # fake_df_kb <可用 KB>：打印一个 PATH，里面的 df 报告这个可用量；设备名与挂载点故意带空格。
  local dir="${WORK}/df-$1"
  mkdir -p "${dir}"
  {
    printf '#!/bin/sh\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
    printf 'echo "/dev/fake disk 2000000000 1 %s 99%% /mnt/with space"\n' "$1"
  } >"${dir}/df"
  chmod +x "${dir}/df"
  printf '%s' "${dir}:${PATH}"
}

run_backup() {
  # run_backup <根目录> <日期> [额外的 KEY=VALUE ...]；日志落到 <根目录>/log。
  local root="$1" day="$2"
  shift 2
  env -u RELAY_CODE_PEPPER RELAY_DB_PATH="${root}/relay/relay.db" \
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
check "生成 relay.db.gz" test -s "${DAY}/relay.db.gz"
check "生成 squeeze.db.gz" test -s "${DAY}/squeeze.db.gz"
check "生成 market.db.gz" test -s "${DAY}/market.db.gz"
check "生成 blocks.tar.gz" test -s "${DAY}/blocks.tar.gz"
check "relay 备份内容可读" test "$(query "${DAY}/relay.db.gz" 'SELECT v FROM t;')" = "relay-row"
check "squeeze 备份内容可读" test "$(query "${DAY}/squeeze.db.gz" 'SELECT v FROM t;')" = "squeeze-row"
check "market 备份内容可读" test "$(query "${DAY}/market.db.gz" 'SELECT v FROM t;')" = "market-row"
check "market 备份通过完整性校验" test "$(query "${DAY}/market.db.gz" 'PRAGMA integrity_check;')" = "ok"
check "日志记录了 market 库备份完成" sh -c "grep '\"event\":\"db.done\"' '${A}/log' | grep -q '\"name\":\"market\"'"
check "生成 chain.db.gz" test -s "${DAY}/chain.db.gz"
check "chain 备份内容可读" test "$(query "${DAY}/chain.db.gz" 'SELECT v FROM t;')" = "chain-row"
check "chain 备份通过完整性校验" test "$(query "${DAY}/chain.db.gz" 'PRAGMA integrity_check;')" = "ok"
check "日志记录了 chain 库备份完成" sh -c "grep '\"event\":\"db.done\"' '${A}/log' | grep -q '\"name\":\"chain\"'"
check "块归档包含 squeeze.json" sh -c "tar -tzf '${DAY}/blocks.tar.gz' | grep -q 'squeeze.json'"
check "块归档包含 core.json" sh -c "tar -tzf '${DAY}/blocks.tar.gz' | grep -q 'core.json'"
check_not "只留压缩后的那份，不留 .db" sh -c "ls '${DAY}' | grep -q '\.db\$'"
check "压缩产物通过 gzip -t" gzip -t "${DAY}/relay.db.gz" "${DAY}/squeeze.db.gz" "${DAY}/market.db.gz" "${DAY}/chain.db.gz"
check "日志带压缩后的字节数" \
  test "$(log_value "${A}/log" db.done chain bytes)" = "$(wc -c 2>/dev/null <"${DAY}/chain.db.gz" | tr -d ' ')"
check "日志带压缩前的字节数" test "$(log_value "${A}/log" db.done chain raw_bytes)" -ge 8192
check "块归档的内部路径不变" sh -c "tar -tzf '${DAY}/blocks.tar.gz' | grep -qx 'blocks/core.json'"
check "日志含完成事件" grep -q '"event":"backup.done"' "${A}/log"
check "日志每行都是 JSON 对象" sh -c "! grep -v '^{.*}\$' '${A}/log' | grep -q ."
check "不残留临时目录" sh -c "! ls -A '${A}/backups' | grep -q '^\.tmp'"

# 同一天重跑：覆盖为最新数据，不报错。
sqlite3 "${A}/relay/relay.db" "INSERT INTO t VALUES('second');"
check "同日重跑退出码为 0" run_backup "${A}" 2026-01-05
check "同日重跑后备份含新行" test "$(query "${DAY}/relay.db.gz" 'SELECT count(*) FROM t;')" = "2"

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
check "缺库时另一个库仍然备份" test -s "${B}/backups/2026-02-01/relay.db.gz"
check "缺 squeeze 库时 market 库仍然备份" test -s "${B}/backups/2026-02-01/market.db.gz"
check "缺库时记录错误日志" grep -q '"level":"error"' "${B}/log"

# market 服务还没写过库（例如 P0 升级到 P1 后尚未启动）：按缺库处理，其余项照常备份。
F="${WORK}/f"
make_fixture "${F}"
rm -f "${F}/market/market.db" "${F}/market/market.db-wal" "${F}/market/market.db-shm"
check_not "缺少 market 库时退出码非 0" run_backup "${F}" 2026-02-01
check "缺 market 库时 relay 库仍然备份" test -s "${F}/backups/2026-02-01/relay.db.gz"
check "缺 market 库时 squeeze 库仍然备份" test -s "${F}/backups/2026-02-01/squeeze.db.gz"
check "缺 market 库时块文件仍然备份" test -s "${F}/backups/2026-02-01/blocks.tar.gz"
check "缺 market 库时日志指出是哪个库" sh -c "grep '\"event\":\"db.missing\"' '${F}/log' | grep -q '\"name\":\"market\"'"

# 链上服务还没写过库（例如 P2 升级到 P3 后尚未启动）：同样按缺库处理，其余项照常备份。
H="${WORK}/h"
make_fixture "${H}"
rm -f "${H}/chain/chain.db" "${H}/chain/chain.db-wal" "${H}/chain/chain.db-shm"
check_not "缺少 chain 库时退出码非 0" run_backup "${H}" 2026-02-01
check "缺 chain 库时 relay 库仍然备份" test -s "${H}/backups/2026-02-01/relay.db.gz"
check "缺 chain 库时 market 库仍然备份" test -s "${H}/backups/2026-02-01/market.db.gz"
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
check_not "源库损坏时不留下坏备份" sh -c "ls '${E}/backups/2026-02-01' | grep -q '^relay'"

# ---------------------------------------------------------------- 旧格式（未压缩的 .db）与同日重跑
G="${WORK}/g"
make_fixture "${G}"
mkdir -p "${G}/backups/2026-02-01"
cp "${G}/squeeze/squeeze.db" "${G}/backups/2026-02-01/squeeze.db"
check "当天已有旧格式备份时重跑成功" run_backup "${G}" 2026-02-01
check "重跑后有新格式" test -s "${G}/backups/2026-02-01/squeeze.db.gz"
check_not "重跑后旧格式不并存" test -e "${G}/backups/2026-02-01/squeeze.db"
check_not "不拿没压缩的旧备份比大小" logged "${G}/log" db.shrunk

# gzip 写出坏文件但退出码是 0：校验不过就不落位，也不留半截文件。
mkdir -p "${WORK}/bad-gzip"
printf '#!/bin/sh\ncase "$1" in -t) exec "%s" "$@" ;; esac\necho broken\n' "$(command -v gzip)" >"${WORK}/bad-gzip/gzip"
chmod +x "${WORK}/bad-gzip/gzip"
before="$(cksum <"${G}/backups/2026-02-01/relay.db.gz" || true)"
check_not "压缩产物损坏时退出码非 0" run_backup "${G}" 2026-02-01 "PATH=${WORK}/bad-gzip:${PATH}"
check "压缩产物损坏时有日志" logged "${G}/log" db.compress_failed '"name":"relay"'
check "当天先前的好备份不被坏产物覆盖" test "$(cksum <"${G}/backups/2026-02-01/relay.db.gz")" = "${before}"

# ---------------------------------------------------------------- 轮转：不删任何产物的最后一份
R="${WORK}/r"
make_fixture "${R}"
mkdir -p "${R}/backups/2026-03-01"
cp "${R}/squeeze/squeeze.db" "${R}/backups/2026-03-01/chain.db" # 旧格式也算一份
mv "${R}/chain/chain.db" "${R}/chain.away"
for d in 02 03 04 05; do run_backup "${R}" "2026-03-${d}" || true; done
check "chain 的最后一份好备份没被轮转掉" test -s "${R}/backups/2026-03-01/chain.db"
check "日志说明保留的是哪个产物的最后一份" logged "${R}/log" rotate.kept 2026-03-01 '"last_copy_of":"chain"'
check_not "其余产物都有更新的一份时照常删除" test -d "${R}/backups/2026-03-02"
mv "${R}/chain.away" "${R}/chain/chain.db"
check "chain 恢复后备份成功" run_backup "${R}" 2026-03-06
check_not "有了更新的一份，旧目录随即删掉" test -d "${R}/backups/2026-03-01"
check "补跑比保留范围更早的日期时成功" run_backup "${R}" 2026-02-01
check "刚补跑出来的那天不会当场被轮转掉" test -s "${R}/backups/2026-02-01/relay.db.gz"

# 天天一个文件都没产出：不留空目录，好备份一直在。
N="${WORK}/n"
make_fixture "${N}"
for d in 01 02 03; do run_backup "${N}" "2026-03-${d}"; done
FULL="$(fake_df_kb 100)"
check_not "磁盘写满时退出码非 0" run_backup "${N}" 2026-03-04 "PATH=${FULL}"
check "磁盘写满时仍然轮转腾空间" logged "${N}/log" rotate.removed 2026-03-01
check_not "一个文件都没产出时删掉当天的空目录" test -e "${N}/backups/2026-03-04"
for d in 05 06 07 08; do run_backup "${N}" "2026-03-${d}" "PATH=${FULL}" || true; done
check "连续失败多天后好备份还在" test -s "${N}/backups/2026-03-03/chain.db.gz"
check "空间不足的日志带需要与可用字节" logged "${N}/log" db.no_space '"name":"chain"' '"need_bytes":"' '"free_bytes":"102400"'
check_not "空间不足时不残留临时目录" sh -c "ls -A '${N}/backups' | grep -q '^\.tmp'"

# ---------------------------------------------------------------- 空间预检的口径
S="${WORK}/s"
make_fixture "${S}"
# 造一个大头都在 -wal 里的库：连接开着时把两个文件一起拷走。
python3 - "${S}/market/market.db" "${S}/wal.db" <<'PY'
import os, shutil, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("CREATE TABLE big(b BLOB)")
conn.executemany("INSERT INTO big VALUES(?)", [(os.urandom(4000),) for _ in range(1000)])
conn.commit()
for ext in ("", "-wal"):
    shutil.copyfile(sys.argv[1] + ext, sys.argv[2] + ext)
PY
rm -f "${S}/market/market.db"*
mv "${S}/wal.db" "${S}/market/market.db"
mv "${S}/wal.db-wal" "${S}/market/market.db-wal"
wal_bytes="$(wc -c <"${S}/market/market.db-wal" | tr -d ' ')"
reserve_kb=$((256 * 1024))
check_not "装不下「未压缩副本 + 压缩产物」时退出码非 0" \
  run_backup "${S}" 2026-02-01 "PATH=$(fake_df_kb $((reserve_kb + wal_bytes * 3 / 2 / 1024)))"
need_bytes="$(log_value "${S}/log" db.no_space market need_bytes || true)"
check "失败的是大库，且需要量算进了 -wal" test "${need_bytes:-0}" -ge $((wal_bytes * 2 + reserve_kb * 1024))
check "放得下的库照常备份" test -s "${S}/backups/2026-02-01/relay.db.gz"
check_not "空间不足的库没有产物" test -e "${S}/backups/2026-02-01/market.db.gz"
check "空间够时成功" run_backup "${S}" 2026-02-01 "PATH=$(fake_df_kb $((reserve_kb + wal_bytes * 5 / 2 / 1024)))"
check "只在 -wal 里的数据也进了备份" test "$(query "${S}/backups/2026-02-01/market.db.gz" 'SELECT count(*) FROM big;')" = "1000"

# ---------------------------------------------------------------- 空库、骤减、权限、落盘
V="${WORK}/v"
make_fixture "${V}"
sqlite3 "${V}/market/market.db" "CREATE TABLE big(b BLOB); INSERT INTO big VALUES(randomblob(300000));"
run_backup "${V}" 2026-02-01
good="$(cksum <"${V}/backups/2026-02-01/chain.db.gz")"
mv "${V}/chain/chain.db" "${V}/chain.away"
sqlite3 "${V}/chain/chain.db" "PRAGMA journal_mode=WAL;" >/dev/null # 服务刚建好文件、还没建表
check_not "源库一张表都没有时退出码非 0" run_backup "${V}" 2026-02-01
check "日志指出是空库" logged "${V}/log" db.empty '"name":"chain"' '"level":"error"'
check "当天已有的好备份保持不动" test "$(cksum <"${V}/backups/2026-02-01/chain.db.gz")" = "${good}"
: >"${V}/chain/chain.db"
check_not "源库是 0 字节时退出码非 0" run_backup "${V}" 2026-02-02
check_not "0 字节的源库不产出备份" test -e "${V}/backups/2026-02-02/chain.db.gz"
rm -f "${V}/chain/chain.db"
mv "${V}/chain.away" "${V}/chain/chain.db"
sqlite3 "${V}/market/market.db" "DELETE FROM big; VACUUM;"
check "库骤减不算失败" run_backup "${V}" 2026-02-03
check "骤减时告警，并带上一份的日期" logged "${V}/log" db.shrunk '"name":"market"' '"level":"warning"' 2026-02-02
check_not "大小没怎么变的库不告警" logged "${V}/log" db.shrunk '"name":"relay"'
run_backup "${V}" 2026-02-04
check "第二天仍然告警，比的还是缩水前那份" logged "${V}/log" db.shrunk '"previous_day":"2026-02-02"'
check_not "备份目录与文件只有属主能读" \
  sh -c "find '${V}/backups/2026-02-04' \( -perm -040 -o -perm -004 -o -perm -010 -o -perm -001 \) | grep -q ."

# 新产物先落盘，再删被它取代的旧目录：反过来的话，中间断电会两头落空。
mkdir -p "${WORK}/spy-sync"
printf '#!/bin/sh\nif [ -s "%s" ] && [ -d "%s" ]; then echo in-order >>"%s"; fi\n' "${V}/backups/2026-02-05/chain.db.gz" \
  "${V}/backups/2026-02-04" "${WORK}/spy-sync/seen" >"${WORK}/spy-sync/sync"
chmod +x "${WORK}/spy-sync/sync"
run_backup "${V}" 2026-02-05 BACKUP_KEEP_DAYS=1 "PATH=${WORK}/spy-sync:${PATH}"
check "产物就位后、删旧目录之前落过盘" test -s "${WORK}/spy-sync/seen"
check_not "落盘之后旧目录照常轮转" test -d "${V}/backups/2026-02-04"

if [ "$(id -u)" -eq 0 ]; then
  printf 'skip - 以 root 运行时权限拦不住读写，跳过权限用例\n'
else
  chmod 000 "${V}/backups/2026-02-05"
  check_not "有读不了的旧目录时退出码非 0" run_backup "${V}" 2026-02-06 BACKUP_KEEP_DAYS=1
  check "日志说清是权限问题" logged "${V}/log" permission.denied 2026-02-05 10001
  check "读不了的目录不会被当成空的删掉" test -d "${V}/backups/2026-02-05"
  chmod 700 "${V}/backups/2026-02-05"
  chmod 300 "${V}/backups"
  check_not "备份根目录读不了时退出码非 0" run_backup "${V}" 2026-02-07
  check "日志指出根目录与属主" logged "${V}/log" permission.denied "\"path\":\"${V}/backups\"" 10001
  chmod 700 "${V}/backups"
  chmod 000 "${V}/relay/relay.db"
  check_not "源库读不了时退出码非 0" run_backup "${V}" 2026-02-07
  check "日志指出读不了的是哪个库" logged "${V}/log" permission.denied "${V}/relay/relay.db"
  chmod 600 "${V}/relay/relay.db"
  chmod 000 "${V}/relay/blocks"
  check_not "块目录读不了时退出码非 0" run_backup "${V}" 2026-02-07
  check "日志指出读不了的是块目录" logged "${V}/log" permission.denied "\"path\":\"${V}/relay/blocks\""
  check_not "不说成一个块都没有" logged "${V}/log" blocks.empty
  chmod 700 "${V}/relay/blocks"
  chmod 000 "${V}/relay"
  check_not "库所在目录进不去时退出码非 0" run_backup "${V}" 2026-02-07
  check "日志指出进不去的目录" logged "${V}/log" permission.denied "\"path\":\"${V}/relay\""
  check_not "不说成库或块目录不存在" grep -Eq '"event":"(db|blocks).missing"' "${V}/log"
  chmod 700 "${V}/relay"
fi

# ---------------------------------------------------------------- 残留的临时目录
mkdir -p "${S}/backups/.tmp.stale1" "${S}/backups/.tmp.fresh1"
: >"${S}/backups/.tmp.stale1/chain.db"
python3 -c 'import os, sys, time
for path, hours in ((sys.argv[1], 13), (sys.argv[2], 11)):
    os.utime(path, (time.time() - hours * 3600,) * 2)' "${S}/backups/.tmp.stale1" "${S}/backups/.tmp.fresh1"
check "有残留时照常成功" run_backup "${S}" 2026-02-02
check_not "清掉 12 小时以前的残留" test -e "${S}/backups/.tmp.stale1"
check "记录清掉了哪个残留" logged "${S}/log" tmp.stale_removed .tmp.stale1
check "不动可能正在跑的另一次备份" test -d "${S}/backups/.tmp.fresh1"

# ---------------------------------------------------------------- 块文件与中继的「临时文件 + rename」竞争
T="${WORK}/t"
make_fixture "${T}"
printf 'half' >"${T}/relay/blocks/.core.json.abc.tmp"
ln -s "${T}/nowhere" "${T}/relay/blocks/gone.json" # 列目录时在、打开时没了
# GNU tar 读到变化中的目录会退出 1；这里让 tar 一碰在线目录就失败，两个平台都能测到。
mkdir -p "${WORK}/strict-tar"
printf '#!/bin/sh\ncase "$*" in *"%s/relay"*) exit 1 ;; esac\nexec "%s" "$@"\n' "${T}" "$(command -v tar)" >"${WORK}/strict-tar/tar"
chmod +x "${WORK}/strict-tar/tar"
(while [ ! -e "${T}/stop" ]; do
  printf '{"block":"core"}' >"${T}/relay/blocks/.core.json.new.tmp"
  mv -f "${T}/relay/blocks/.core.json.new.tmp" "${T}/relay/blocks/core.json"
done) &
swapper=$!
check "块文件不停被替换时备份仍成功" run_backup "${T}" 2026-02-01 "PATH=${WORK}/strict-tar:${PATH}"
: >"${T}/stop"
wait "${swapper}" 2>/dev/null || true
BLOCKS_TAR="${T}/backups/2026-02-01/blocks.tar.gz"
check "打包的是完整内容" test "$(tar -xzOf "${BLOCKS_TAR}" blocks/core.json 2>/dev/null)" = '{"block":"core"}'
check "归档里只有两个块，没有点开头的临时文件" \
  test "$(tar -tzf "${BLOCKS_TAR}" 2>/dev/null | grep -v '/$' | sort | tr '\n' ' ')" = "blocks/core.json blocks/squeeze.json "
check "中途消失的块文件告警后跳过" logged "${T}/log" blocks.file_skipped gone.json '"level":"warning"'
rm -f "${T}/relay/blocks/"*.json
check "一个块都没有时成功" run_backup "${T}" 2026-02-02
check_not "一个块都没有时不产出空归档（免得把旧的顶出保留范围）" test -e "${T}/backups/2026-02-02/blocks.tar.gz"

# ---------------------------------------------------------------- 备份期间一直有写入
# 链上服务每隔几秒落一次库。逐段拷贝时只要别的进程提交过，SQLite 就会从头再拷：
# 库大到「拷一遍的时间」超过写入间隔后，不固定快照的备份永远结束不了。
# 上限要分得清「慢」和「拷不完」：机器很忙时正常的备份也会超过 10 秒，所以给到 30 秒。
readonly BUSY_LIMIT_S=30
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
  test "$(query "${W}/backups/2026-02-01/chain.db.gz" 'PRAGMA integrity_check;')" = "ok"
check "写入期间的备份内容完整" \
  test "$(query "${W}/backups/2026-02-01/chain.db.gz" 'SELECT count(*) FROM big;')" = "80000"
check "测试期间写方确实提交过" \
  test "$(sqlite3 "${W}/chain/chain.db" 'SELECT count(*) > 10 FROM ticks;' 2>&1)" = "1"

finish
