#!/usr/bin/env bash
# ops/restore.sh 的黑盒测试：列清单、完整与单库恢复、命名备份、恢复前校验、失败与被终止时复原、运行中检测、胡椒核对。
# 不依赖 Docker，只需要 bash、sqlite3 与 python3。用法：bash ops/tests/test_restore.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/restore-test.XXXXXX")"
trap 'chmod -R u+rwx "${WORK}"; rm -rf "${WORK}"' EXIT
readonly DAY="2026-01-05"
readonly PEPPER_VALUE="test-only-0123456789abcdef0123456789abcdef"
readonly DBS="relay squeeze market chain"

set_rows() {
  # set_rows <根目录> <值>：四个库都只剩一行该值，块文件内容也换成该值。
  local root="$1" name
  for name in ${DBS}; do
    sqlite3 "${root}/${name}/${name}.db" "CREATE TABLE IF NOT EXISTS t(v TEXT); DELETE FROM t; INSERT INTO t VALUES('$2');"
  done
  printf '{"v":"%s"}' "$2" >"${root}/relay/blocks/core.json"
}

rows() {
  # rows <根目录>：四个库与块文件当前的内容，拼成一行。
  local root="$1" name out=""
  for name in ${DBS}; do out="${out}$(sqlite3 "${root}/${name}/${name}.db" 'SELECT v FROM t;' 2>&1 || true) "; done
  printf '%s%s' "${out}" "$(cat "${root}/relay/blocks/core.json" 2>/dev/null || true)"
}

files() {
  # files <根目录>：数据目录里全部文件的相对路径（sqlite 自己随时会建会删的 -shm / -wal 除外）。
  (cd "$1" && find relay squeeze market chain | grep -Ev -- '-(shm|wal)$' | LC_ALL=C sort)
}

with_env() {
  # with_env <根目录> <命令...>：带齐两个脚本要的环境变量执行；日志落到 <根目录>/log。
  local root="$1"
  shift
  env -u RELAY_CODE_PEPPER -u RESTORE_FORCE -u RELAY_ARCHIVE_DB_PATH -u BACKUP_ARCHIVE \
    RELAY_DB_PATH="${root}/relay/relay.db" SQUEEZE_DB_PATH="${root}/squeeze/squeeze.db" \
    MARKET_DB_PATH="${root}/market/market.db" CHAIN_DB_PATH="${root}/chain/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=200 "$@" 2>"${root}/log"
}

restore() {
  # restore <根目录> [KEY=VALUE ...] -- [restore.sh 的参数 ...]；脚本主进程的 pid 记在 <根目录>/pid。
  local root="$1"
  local vars=()
  shift
  while [ "$1" != "--" ]; do
    vars+=("$1")
    shift
  done
  shift
  with_env "${root}" ${vars[@]+"${vars[@]}"} bash -c 'echo $$ >"$0/pid"; exec bash "$@"' "${root}" \
    "${OPS_DIR}/restore.sh" "$@"
}

make_backup() {
  # make_backup <根目录> [KEY=VALUE ...]：造数据（值为 old）、备份，再把线上数据改成 new。
  local root="$1" name
  shift
  mkdir -p "${root}/relay/blocks" "${root}/squeeze" "${root}/market" "${root}/chain" "${root}/backups"
  for name in relay market chain; do sqlite3 "${root}/${name}/${name}.db" "PRAGMA journal_mode=WAL;" >/dev/null; done
  set_rows "${root}" old
  with_env "${root}" "BACKUP_DATE=${DAY}" "$@" bash "${OPS_DIR}/backup.sh"
  set_rows "${root}" new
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

shim() {
  # shim <名字> <脚本体>：造一个排在 PATH 最前面的假命令，打印新的 PATH；脚本体里用 $REAL 调真的。
  local dir
  dir="$(mktemp -d "${WORK}/shim.XXXXXX")"
  printf '#!/bin/bash\nREAL="%s"\n%s\n' "$(command -v "$1")" "$2" >"${dir}/$1"
  chmod +x "${dir}/$1"
  printf '%s' "${dir}:${PATH}"
}

saved_count() {
  # saved_count <根目录>：数据目录里「恢复前」的保留件个数。
  files "$1" | grep -c 'before-restore' || true
}

readonly OLD='old old old old {"v":"old"}'
readonly NEW='new new new new {"v":"new"}'

# ---------------------------------------------------------------- 列清单
A="${WORK}/a"
make_backup "${A}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
mkdir -p "${A}/backups/2026-01-04" "${A}/backups/not-a-day"
cp "${A}/market/market.db" "${A}/backups/2026-01-04/market.db"
before="$(files "${A}")"
check "不带日期时退出码为 0" restore "${A}" --
listing="$(restore "${A}" -- || true)"
check "清单里有新格式的那天及其内容" sh -c "printf '%s\n' '${listing}' | grep '^${DAY}' | grep 'relay.db.gz' | grep -q 'blocks.tar.gz'"
check "清单里有旧格式的那天" sh -c "printf '%s\n' '${listing}' | grep '^2026-01-04' | grep -q 'market.db'"
check_not "清单不列没有产物的其他目录" sh -c "printf '%s\n' '${listing}' | grep -q not-a-day"
check "列清单不改任何东西" test "$(files "${A}")|$(rows "${A}")" = "${before}|${NEW}"

# ---------------------------------------------------------------- 完整恢复
check "完整恢复成功" restore "${A}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}" -- "${DAY}"
check "四个库与块文件都回到备份时的内容" test "$(rows "${A}")" = "${OLD}"
# shellcheck disable=SC2010 # 文件名都是脚本自己生成的，没有特殊字符
saved="$(ls "${A}/relay" | grep -E '^relay\.db\.before-restore-[0-9]{8}T[0-9]{6}Z$' || true)"
check "旧库按 <库>.before-restore-<UTC 时间戳> 保留" test -n "${saved}"
check "保留的旧库打得开，内容是恢复前的" test "$(sqlite3 "${A}/relay/${saved:-none}" 'SELECT v FROM t;' 2>&1)" = "new"
check "旧的块目录也保留" sh -c "cat '${A}'/relay/blocks.before-restore-*/core.json | grep -q new"
check_not "不残留临时目录" sh -c "find '${A}' -name '.restore-tmp.*' | grep -q ."
check "提示恢复中继库会让吊销、延期、踢人回退" logged "${A}" restore.relay_reverted 吊销 延期 踢
check "提示旧库在哪、怎么删" logged "${A}" restore.old_kept "${A}/relay/${saved}" "--profile tools run --rm backup sh -c"
check_not "恢复出来的库与块文件只有属主能读" \
  sh -c "find '${A}/relay/relay.db' '${A}/market/market.db' '${A}/relay/blocks' \( -perm -040 -o -perm -004 \) | grep -q ."
check_not "日志每行都是 JSON 对象" sh -c "grep -v '^{.*}\$' '${A}/log' | grep -q ."
check_not "胡椒不进日志" grep -q "${PEPPER_VALUE}" "${A}/log"

# 紧接着再恢复一次：时间戳可能落在同一秒，先前保留的旧库不能被盖掉。
check "马上再恢复一次成功" restore "${A}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}" -- "${DAY}"
# shellcheck disable=SC2010 # 文件名都是脚本自己生成的，没有特殊字符
check "两次的保留件都在" test "$(ls "${A}/relay" | grep -c '^relay\.db\.before-restore-[0-9TZ]*$')" = "2"

# 标准输出里的删除命令照抄就能用：拿假的 docker 执行「backup」后面那一段。
DOCKER="$(shim docker-stub 'exit 0')" && mv "${DOCKER%%:*}/docker-stub" "${DOCKER%%:*}/docker"
printf '#!/bin/bash\nwhile [ "$1" != backup ]; do shift; done\nshift\nexec "$@"\n' >"${DOCKER%%:*}/docker"
commands="$(restore "${A}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}" -- "${DAY}" market | grep '^docker compose ' || true)"
kept="$(saved_count "${A}")"
check "删除命令执行成功" env "PATH=${DOCKER}" bash -ec "${commands:-false}"
check "只删掉这一次保留的旧库" test "$(saved_count "${A}")" = "$((kept - 1))"

# ---------------------------------------------------------------- 只恢复点名的库；旧格式
B="${WORK}/b"
make_backup "${B}"
gzip -dc "${B}/backups/${DAY}/market.db.gz" >"${B}/backups/${DAY}/market.db"
rm "${B}/backups/${DAY}/market.db.gz" "${B}/backups/${DAY}/chain.db.gz"
check "旧格式的单库恢复成功" restore "${B}" -- "${DAY}" market
check "只动了点名的库" test "$(rows "${B}")" = 'new new old new {"v":"new"}'
check_not "只恢复 market 时不提示中继库的事" logged "${B}" restore.relay_reverted
check "那天缺一个库时，完整恢复被拒（1）" test "$(exit_code restore "${B}" -- "${DAY}")" = "1"
check "日志指出缺的是哪个库、那天有什么" logged "${B}" restore.missing '"name":"chain"' 'market.db'
check "被拒时什么都没换" test "$(rows "${B}")" = 'new new old new {"v":"new"}'
rm "${B}/backups/${DAY}/blocks.tar.gz"
check "备份时没有块文件：点名的库照样能恢复" restore "${B}" -- "${DAY}" relay squeeze
check_not "点名要恢复块文件而备份里没有：拒绝" restore "${B}" -- "${DAY}" blocks

# ---------------------------------------------------------------- 新机器：线上还没有库；备份里没有块文件只告警
C="${WORK}/c"
make_backup "${C}"
rm -rf "${C:?}/relay/blocks" "${C:?}/relay/relay.db" "${C:?}/squeeze/squeeze.db" "${C:?}/market/market.db" "${C:?}/chain/chain.db"
rm -f "${C:?}/relay/relay.db-wal" "${C:?}/market/market.db-wal" "${C:?}/chain/chain.db-wal"
check "线上没有库时也能恢复" restore "${C}" -- "${DAY}"
check "新机器上内容齐全" test "$(rows "${C}")" = "${OLD}"
check "没有旧库就没有保留件" test "$(saved_count "${C}")" = "0"
rm "${C}/backups/${DAY}/blocks.tar.gz"
check "备份里没有块文件时，完整恢复只告警" restore "${C}" -- "${DAY}"
check "告警写明跳过了块文件" logged "${C}" restore.blocks_absent '"level":"warning"'

# ---------------------------------------------------------------- 旧的 -wal / -shm / -journal 不能被回放进新库
D="${WORK}/d"
make_backup "${D}"
# 连接开着时把库与 -wal 一起拷走：得到「提交了但还没合并」的一对文件，正是服务被强杀后的样子。
python3 - "${D}/relay/relay.db" "${D}/crash.db" <<'PY'
import shutil, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("UPDATE t SET v='in-wal'")
conn.commit()
for ext in ("", "-wal", "-shm"):
    shutil.copyfile(sys.argv[1] + ext, sys.argv[2] + ext)
PY
for ext in "" -wal -shm; do mv "${D}/crash.db${ext}" "${D}/relay/relay.db${ext}"; done
printf 'stale journal' >"${D}/squeeze/squeeze.db-journal"
check "跳过运行检测（RESTORE_FORCE=1）时成功" restore "${D}" RESTORE_FORCE=1 -- "${DAY}"
check_not "目标旁边没有旧的 -wal / -shm / -journal" \
  sh -c "ls '${D}/relay' '${D}/squeeze' | grep -Eq '^(relay|squeeze)\.db-(wal|shm|journal)\$'"
check "恢复出来的是备份的内容" test "$(rows "${D}")" = "${OLD}"
# shellcheck disable=SC2010 # 文件名都是脚本自己生成的，没有特殊字符
saved="$(ls "${D}/relay" | grep -E '^relay\.db\.before-restore-[0-9TZ]+$' || true)"
check "旧库连同它的 -wal 一起保留，未合并的数据没丢" test "$(sqlite3 "${D}/relay/${saved:-none}" 'SELECT v FROM t;' 2>&1)" = "in-wal"
check "跳过检测时有告警" logged "${D}" restore.forced '"level":"warning"'

# ---------------------------------------------------------------- 服务仍在运行
E="${WORK}/e"
make_backup "${E}"
# 空闲的连接（读过一次、没有在途事务），服务平时就是这个样子。
python3 - "${E}/chain/chain.db" "${E}/ready" "${E}/stop" <<'PY' &
import os, pathlib, sqlite3, sys, time
conn = sqlite3.connect(sys.argv[1])
conn.execute("SELECT count(*) FROM t").fetchall()
pathlib.Path(sys.argv[2]).touch()
deadline = time.monotonic() + 40
while not os.path.exists(sys.argv[3]) and time.monotonic() < deadline:
    time.sleep(0.05)
PY
holder=$!
while [ ! -e "${E}/ready" ]; do sleep 0.05; done
check "有服务开着库时拒绝恢复（1）" test "$(exit_code restore "${E}" -- "${DAY}")" = "1"
check "日志指出哪个库在用并提示先停服务" logged "${E}" restore.in_use '"name":"chain"' "docker compose" stop
check "拒绝时什么都没换" test "$(rows "${E}")|$(saved_count "${E}")" = "${NEW}|0"
check "没被占用的库可以单独恢复" restore "${E}" -- "${DAY}" market
: >"${E}/stop"
wait "${holder}" 2>/dev/null || true
check "服务停掉后可以恢复" restore "${E}" -- "${DAY}"
check "WAL 库确认空闲" logged "${E}" restore.idle '"name":"relay"'
# 这里的 squeeze 库是回滚日志模式，即 2026-12-24 之前的版本留下的样子。
check_not "不是 WAL 的旧 squeeze 库不声称它空闲" logged "${E}" restore.idle '"name":"squeeze"'
check "判断不了时告警，说明是旧库并要人确认已停" \
  logged "${E}" restore.idle_unknown '"name":"squeeze"' '"level":"warning"' "2026-12-24 之前" "请确认 squeeze 已停"
sqlite3 "${E}/squeeze/squeeze.db" "PRAGMA journal_mode=WAL;" >/dev/null
restore "${E}" -- "${DAY}" squeeze >/dev/null
check "转成 WAL 之后，squeeze 与其他库一样能确认空闲" logged "${E}" restore.idle '"name":"squeeze"'

# 线上库已经损坏（最常见的恢复理由）：SQLite 判断不了有没有人在用，要人确认后强制。
printf 'garbage, not a database, long enough to be read as a header by sqlite' >"${E}/squeeze/squeeze.db"
check "线上库损坏时先拒绝（1）" test "$(exit_code restore "${E}" -- "${DAY}" squeeze)" = "1"
check "日志说明判断不了，并给出能照抄的强制命令" logged "${E}" restore.in_use_unknown \
  "docker compose -f ops/compose.yml --profile tools run --rm -e RESTORE_FORCE=1 backup restore.sh ${DAY} squeeze"
check "确认后强制恢复成功" restore "${E}" RESTORE_FORCE=1 -- "${DAY}" squeeze
check "损坏的库换成了备份" test "$(sqlite3 "${E}/squeeze/squeeze.db" 'SELECT v FROM t;' 2>&1)" = "old"

# ---------------------------------------------------------------- 先全部校验，再动线上的库
F="${WORK}/f"
make_backup "${F}"
before="$(files "${F}")"
cp "${F}/backups/${DAY}/chain.db.gz" "${F}/chain.good.gz"
printf 'broken' >"${F}/backups/${DAY}/chain.db.gz"
check "最后一个库的压缩包损坏：拒绝（1）" test "$(exit_code restore "${F}" -- "${DAY}")" = "1"
check "日志指出损坏的压缩包，带 gzip 的原话" logged "${F}" restore.gzip_failed '"name":"chain"' '"stderr":"' gzip:
check "压缩包损坏时什么都没换" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
printf 'this decompresses fine but is not a database at all, really not' | gzip -c >"${F}/backups/${DAY}/chain.db.gz"
check "解压正常但库是坏的：拒绝（1）" test "$(exit_code restore "${F}" -- "${DAY}")" = "1"
check "日志指出完整性校验不过" logged "${F}" restore.integrity_failed '"name":"chain"'
check "库是坏的时什么都没换" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
sqlite3 "${F}/empty.db" "PRAGMA journal_mode=WAL;" >/dev/null
gzip -c "${F}/empty.db" >"${F}/backups/${DAY}/chain.db.gz"
check "备份里的库一张表都没有：拒绝（1）" test "$(exit_code restore "${F}" -- "${DAY}")" = "1"
check "日志指出是空库" logged "${F}" restore.empty '"name":"chain"'
check "空库被拒时什么都没换" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
cp "${F}/chain.good.gz" "${F}/backups/${DAY}/chain.db.gz"
NO_SPACE="$(shim df 'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; echo "/dev/x 9 9 100 99% /"')"
check "目标卷空间不够：拒绝（1）" test "$(exit_code restore "${F}" "PATH=${NO_SPACE}" -- "${DAY}")" = "1"
check "空间不足的日志带需要与可用字节" logged "${F}" restore.no_space '"need_bytes":"' '"free_bytes":"102400"'
check "空间不够时什么都没换" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"

# ---------------------------------------------------------------- 换到一半失败：全部复原
MV_FAIL="$(shim mv 'case "$*" in *restore-tmp*"/chain/chain.db") echo "mv: no" >&2; exit 1 ;; esac; exec "$REAL" "$@"')"
check "替换到第四个库时失败：退出码 1" test "$(exit_code restore "${F}" "PATH=${MV_FAIL}" -- "${DAY}")" = "1"
check "已经换掉的全部复原" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
check "日志记录了复原" logged "${F}" restore.rolled_back
# 信号要发给脚本的主进程（它的 pid 在 <根目录>/pid），假命令的父进程只是个子 shell。
MV_TERM="$(shim mv '"$REAL" "$@"; case "$*" in *restore-tmp*"/market/market.db") kill -TERM "$(cat "'"${F}"'/pid")" ;; esac')"
check "替换到一半被终止：退出码 1" test "$(exit_code restore "${F}" "PATH=${MV_TERM}" -- "${DAY}")" = "1"
check "被终止时也全部复原" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
check "被终止时记录了复原" logged "${F}" restore.rolled_back
# 第 6 次改名起出事：一种是从那时起每次都来一个终止信号，一种是那次改名失败、随后复原时才来信号。
for how in signal error; do
  rm -f "${F}/moves"
  MV_TWICE="$(shim mv 'n=$(($(cat "'"${F}"'/moves" 2>/dev/null || echo 0) + 1)); echo "$n" >"'"${F}"'/moves"
    if [ "$n" -eq 6 ] && [ '"${how}"' = error ]; then echo "mv: no" >&2; exit 1; fi
    "$REAL" "$@"; if [ "$n" -ge 6 ]; then kill -TERM "$(cat "'"${F}"'/pid")"; fi')"
  check "（${how}）复原时又收到信号：退出码 1" test "$(exit_code restore "${F}" "PATH=${MV_TWICE}" -- "${DAY}")" = "1"
  check "（${how}）复原期间确实收到过信号" test "$(cat "${F}/moves")" -ge 8
  check "（${how}）复原不被信号打断" test "$(files "${F}")|$(rows "${F}")" = "${before}|${NEW}"
done
mkdir -p "${F}/chain/.restore-tmp.stale1"
python3 -c 'import os, sys, time
os.utime(sys.argv[1], (time.time() - 13 * 3600,) * 2)' "${F}/chain/.restore-tmp.stale1"
SYNC="$(shim sync 'cat "'"${F}"'/relay/blocks/core.json" >>"'"${F}"'/synced"')"
check "同一份备份随后能正常恢复" restore "${F}" "PATH=${SYNC}" -- "${DAY}"
check "换上之前、之后各落一次盘" test "$(cat "${F}/synced" 2>/dev/null)" = '{"v":"new"}{"v":"old"}'
check "恢复后的内容正确" test "$(rows "${F}")" = "${OLD}"
check_not "顺带清掉以前强杀留下的临时目录" test -e "${F}/chain/.restore-tmp.stale1"

# ---------------------------------------------------------------- 命名备份
G="${WORK}/g"
make_backup "${G}"
readonly NAME="pre-upgrade-20261224-1000"
with_env "${G}" bash "${OPS_DIR}/backup.sh" "${NAME}" || true
set_rows "${G}" newer
listing="$(restore "${G}" -- || true)"
check "清单里命名备份另起一段" \
  sh -c "printf '%s\n' '${listing}' | sed -n '/^命名备份/,\$p' | grep '^${NAME}' | grep -q 'relay.db.gz'"
check_not "日期那一段里没有命名备份" sh -c "printf '%s\n' '${listing}' | sed '/^命名备份/,\$d' | grep -q '${NAME}'"
check "按名字恢复单个库" restore "${G}" -- "${NAME}" squeeze
check "只动了点名的库" test "$(rows "${G}")" = 'newer new newer newer {"v":"newer"}'
check "按名字完整恢复" restore "${G}" -- "${NAME}"
check "内容是命名备份那一刻的" test "$(rows "${G}")" = "${NEW}"
check "没有这个名字的备份：1" test "$(exit_code restore "${G}" -- no-such-name)" = "1"
check "名字不合规：2" test "$(exit_code restore "${G}" -- ../backups)" = "2"

# ---------------------------------------------------------------- 备份时发现变小了很多的产物
printf '2026-01-01 999999\n' >"${G}/backups/${DAY}/market.shrunk"
check "清单里在变小的那份旁边注明" sh -c "printf '%s\n' '$(restore "${G}" -- || true)' | grep '^${DAY}' | grep -q 'market.db.gz=[0-9]*（比之前小很多）'"
check "带标记的产物仍可恢复" restore "${G}" -- "${DAY}" market
check "恢复时告警，并指出之前那份" logged "${G}" restore.shrunk '"level":"warning"' '"name":"market"' 2026-01-01
restore "${G}" -- "${DAY}" chain >/dev/null
check_not "没有标记的不告警" logged "${G}" restore.shrunk

# ---------------------------------------------------------------- 权限问题要说成权限问题
if [ "$(id -u)" -eq 0 ]; then
  printf 'skip - 以 root 运行时权限拦不住读写，跳过权限用例\n'
else
  chmod 000 "${G}/backups/${DAY}/chain.db.gz"
  check "备份文件读不了：拒绝（1）" test "$(exit_code restore "${G}" -- "${DAY}")" = "1"
  check "日志说清是权限、属主该是谁" logged "${G}" permission.denied "${DAY}/chain.db.gz" 10001
  check_not "不说成压缩包损坏" logged "${G}" restore.gzip_failed
  chmod 000 "${G}/backups/${DAY}"
  check "那天的目录读不了：拒绝（1）" test "$(exit_code restore "${G}" -- "${DAY}")" = "1"
  check "日志指出读不了的目录" logged "${G}" permission.denied "backups/${DAY}\""
  check_not "不说成备份里缺东西" logged "${G}" restore.missing
  check "列清单时有目录读不了：退出码 1" test "$(exit_code restore "${G}" --)" = "1"
  check "其余的照样列出来" sh -c "printf '%s\n' '$(restore "${G}" -- || true)' | grep -q '^${NAME}'"
  chmod 700 "${G}/backups/${DAY}"
  chmod 000 "${G}/backups"
  check "备份根目录读不了时列清单：退出码 1" test "$(exit_code restore "${G}" --)" = "1"
  check "日志说是权限问题" logged "${G}" permission.denied "\"path\":\"${G}/backups\""
  check_not "不说成没有备份" logged "${G}" list.empty
  chmod 700 "${G}/backups"
  # 线上的库归 root：改回属主就好，不该引导人强制恢复、回退到旧备份。
  : >"${G}/relay/relay.db-wal"
  for mode in 000 444; do
    chmod "${mode}" "${G}/relay/relay.db"
    check "线上的库权限是 ${mode}：拒绝（1）" test "$(exit_code restore "${G}" -- "${DAY}" relay)" = "1"
    check "（${mode}）日志说是权限问题" logged "${G}" permission.denied "\"path\":\"${G}/relay/relay.db\"" 10001
    check_not "（${mode}）不说可能损坏，也不提强制" grep -Eq '损坏|RESTORE_FORCE' "${G}/log"
    check "（${mode}）强制开关也绕不过去" test "$(exit_code restore "${G}" RESTORE_FORCE=1 -- "${DAY}" relay)" = "1"
    fix="$(grep '"event":"permission.denied"' "${G}/log" | sed -e 's/.*\(docker compose [^"]*\)".*/\1/' || true)"
    check "（${mode}）属主没错时给的命令照抄就能修好" env "PATH=${DOCKER}" bash -ec "${fix:-false}; [ -r '${G}/relay/relay.db' ]; [ -w '${G}/relay/relay.db' ]"
  done
  # 造不出归别人的文件，拿系统里归 root 的 /etc/hosts 看生成的命令；假的 chown 只记参数，不会真改。
  printf '#!/bin/sh\necho "$@" >"%s/chowned"\n' "${G}" >"${DOCKER%%:*}/chown"
  chmod +x "${DOCKER%%:*}/chown"
  fix="$(SERVICE=t BACKUP_DIR="${G}/backups" bash -c '. "$0"; fix_access_command /etc/hosts' "${OPS_DIR}/backup-lib.sh" || true)"
  check "归别人时给的是改属主的完整命令" test "${fix}" = \
    "docker compose -f ops/compose.yml --profile tools run --rm --user 0 --cap-add CHOWN backup sh -c 'chown 10001:10001 /etc/hosts*'"
  env "PATH=${DOCKER}" bash -c "${fix:-false}" || true
  check "通配符在容器里的 sh 中展开" grep -Eq '^10001:10001 /etc/hosts( |$)' "${G}/chowned"
  chmod 444 "${G}/relay/relay.db-wal"
  check "附属文件权限不对时同样拒绝" test "$(exit_code restore "${G}" -- "${DAY}" relay)" = "1"
  check "日志指出是哪个附属文件" logged "${G}" permission.denied "relay.db-wal\""
  chmod 600 "${G}/relay/relay.db-wal"
  check "权限改好后可以恢复" restore "${G}" -- "${DAY}" relay
fi

# ---------------------------------------------------------------- 胡椒核对
P="${WORK}/p"
make_backup "${P}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
check "胡椒不一致：拒绝恢复中继库（1）" test "$(exit_code restore "${P}" RELAY_CODE_PEPPER=another-pepper -- "${DAY}")" = "1"
check "日志明说后果与办法" logged "${P}" restore.pepper_mismatch "胡椒与备份时不同，恢复后所有订阅码都会失效，请先放回原来的 ops/.env"
check "胡椒不一致时什么都没换" test "$(rows "${P}")|$(saved_count "${P}")" = "${NEW}|0"
check_not "强制开关不绕过胡椒核对" restore "${P}" RELAY_CODE_PEPPER=another-pepper RESTORE_FORCE=1 -- "${DAY}"
check "不涉及中继库时不看胡椒" restore "${P}" RELAY_CODE_PEPPER=another-pepper -- "${DAY}" squeeze
check "没给胡椒时告警但能恢复" restore "${P}" -- "${DAY}" relay
check "告警说明没法核对" logged "${P}" restore.pepper_unchecked '"level":"warning"'
rm "${P}/backups/${DAY}/pepper.fingerprint"
check "备份里没有指纹时告警但能恢复" restore "${P}" "RELAY_CODE_PEPPER=${PEPPER_VALUE}" -- "${DAY}" relay
check "没有指纹时也告警" logged "${P}" restore.pepper_unchecked 指纹

# ---------------------------------------------------------------- 快照归档库要点名才恢复
sqlite3 "${P}/archive.db" "CREATE TABLE t(v TEXT); INSERT INTO t VALUES('snapshot');"
with_env "${P}" BACKUP_ARCHIVE=1 "RELAY_ARCHIVE_DB_PATH=${P}/archive.db" BACKUP_DATE=2026-01-06 bash "${OPS_DIR}/backup.sh"
rm "${P}/archive.db"
check "点名恢复归档库成功" restore "${P}" "RELAY_ARCHIVE_DB_PATH=${P}/archive.db" -- 2026-01-06 relay_archive
check "归档库内容可读" test "$(sqlite3 "${P}/archive.db" 'SELECT v FROM t;' 2>&1)" = "snapshot"
check "没给归档库路径：配置错误（2）" test "$(exit_code restore "${P}" -- 2026-01-06 relay_archive)" = "2"

# ---------------------------------------------------------------- 参数与配置错误
check "缺少必填变量：配置错误（2）" test "$(exit_code restore "${P}" CHAIN_DB_PATH= -- "${DAY}")" = "2"
check "日志指出缺的变量" grep -q CHAIN_DB_PATH "${P}/log"
check "日期格式不对：2" test "$(exit_code restore "${P}" -- 20260105)" = "2"
check "库名不认得：2" test "$(exit_code restore "${P}" -- "${DAY}" nosuch)" = "2"
check "RESTORE_FORCE 写了别的值：2" test "$(exit_code restore "${P}" RESTORE_FORCE=yes -- "${DAY}")" = "2"
check "那天没有备份：1" test "$(exit_code restore "${P}" -- 2020-01-01)" = "1"

finish
