#!/usr/bin/env bash
# ops/backup.sh 的黑盒测试：归档库可选备份（BACKUP_ARCHIVE）、命名备份、缩水标记、胡椒指纹、中途被终止。
# 不依赖 Docker，只需要 bash、sqlite3 与 python3。用法：bash ops/tests/test_p4_backup.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p4-backup-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly ARCHIVE="relay_archive.db"
BACKUP_ARGS=() # 传给 backup.sh 的参数；命名备份时由 run_named 填

query() {
  # query <备份产物 .db.gz> <SQL>：解压到临时文件再查，不动备份本身。
  rm -f "${WORK}/query.db"*
  gzip -dc "$1" 2>/dev/null >"${WORK}/query.db" && sqlite3 "${WORK}/query.db" "$2" 2>/dev/null
}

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
  env -u BACKUP_ARCHIVE -u RELAY_ARCHIVE_DB_PATH -u RELAY_CODE_PEPPER \
    RELAY_DB_PATH="${root}/relay.db" SQUEEZE_DB_PATH="${root}/squeeze.db" \
    MARKET_DB_PATH="${root}/market.db" CHAIN_DB_PATH="${root}/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=5000 BACKUP_DATE="${day}" \
    "$@" bash -c 'echo $$ >"$0/pid"; exec bash "$@"' "${root}" \
    "${OPS_DIR}/backup.sh" ${BACKUP_ARGS[@]+"${BACKUP_ARGS[@]}"} 2>"${root}/log"
}

run_named() {
  # run_named <根目录> <备份的名字> [额外的 KEY=VALUE ...]
  local root="$1"
  local BACKUP_ARGS=("$2")
  shift 2
  run_backup "${root}" 2026-06-30 "$@"
}

logged() {
  # logged <根目录> <事件> [片段 ...]：日志里有一行同时含该事件与全部片段。
  local lines piece
  lines="$(grep "\"event\":\"$2\"" "$1/log")" || return 1
  shift 2
  for piece in "$@"; do lines="$(printf '%s\n' "${lines}" | grep -F -- "${piece}")" || return 1; done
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
check_not "没有 BACKUP_ARCHIVE 时不产出归档库备份" test -e "${A}/backups/2026-03-01/${ARCHIVE}.gz"
check "其余库不受影响" test -s "${A}/backups/2026-03-01/market.db.gz"
for off in "" 0; do
  check "BACKUP_ARCHIVE='${off}' 等于关，也不要求归档库路径" run_backup "${A}" 2026-03-02 "BACKUP_ARCHIVE=${off}"
  check_not "BACKUP_ARCHIVE='${off}' 时不产出归档库备份" test -e "${A}/backups/2026-03-02/${ARCHIVE}.gz"
done

# ---------------------------------------------------------------- 每周一份
check "打开后第一次就备份" run_with_archive "${A}" 2026-03-03
check "归档库备份内容可读" \
  test "$(query "${A}/backups/2026-03-03/${ARCHIVE}.gz" 'SELECT v FROM t;' || true)" = "snapshot"
for day in 2026-03-04 2026-03-09; do
  check "七天之内的 ${day} 成功" run_with_archive "${A}" "${day}"
  check_not "七天之内的 ${day} 不再备份归档库" test -e "${A}/backups/${day}/${ARCHIVE}.gz"
done
check "跳过时日志写明上一份在哪天" sh -c "grep '\"event\":\"archive.skipped\"' '${A}/log' | grep -q '2026-03-03'"
check "满七天再备份一次" run_with_archive "${A}" 2026-03-10
check "满七天那天产出了归档库备份" test -s "${A}/backups/2026-03-10/${ARCHIVE}.gz"

sqlite3 "${A}/${ARCHIVE}" "INSERT INTO t VALUES('later');"
check "备份当天重跑成功" run_with_archive "${A}" 2026-03-10
check "当天重跑覆盖成最新数据" \
  test "$(query "${A}/backups/2026-03-10/${ARCHIVE}.gz" 'SELECT count(*) FROM t;' || true)" = "2"
check "跨月、跨年也按七天算" run_with_archive "${A}" 2027-01-02
check "跨年那天产出了归档库备份" test -s "${A}/backups/2027-01-02/${ARCHIVE}.gz"
check "跨年后第六天成功" run_with_archive "${A}" 2027-01-08
check_not "跨年后第六天不再备份" test -e "${A}/backups/2027-01-08/${ARCHIVE}.gz"

# 保留天数小于七天时，上一份会超出保留范围：在有更新的一份之前不能删，否则会有几天「一份都没有」。
B="${WORK}/b"
make_fixture "${B}"
for day in 2026-04-01 2026-04-02 2026-04-03 2026-04-07; do run_with_archive "${B}" "${day}" BACKUP_KEEP_DAYS=2 >/dev/null; done
check "唯一一份归档库备份超出保留天数也不删" test -s "${B}/backups/2026-04-01/${ARCHIVE}.gz"
check "日志说明保留的原因" sh -c "grep '\"event\":\"rotate.kept\"' '${B}/log' | grep -q '\"last_copy_of\":\"relay_archive\"'"
check_not "没有归档库的旧目录照常轮转" test -d "${B}/backups/2026-04-02"
check "满七天后再备份成功" run_with_archive "${B}" 2026-04-08 BACKUP_KEEP_DAYS=2
check "满七天后产出新的一份" test -s "${B}/backups/2026-04-08/${ARCHIVE}.gz"
check_not "有了新的一份，旧的随即删掉" test -d "${B}/backups/2026-04-01"

# 归档备份关掉之后，旧的归档库不再是要保的东西：不能让它所在的那一整天永久留着。
F="${WORK}/f"
make_fixture "${F}"
run_with_archive "${F}" 2026-04-01 BACKUP_KEEP_DAYS=1
run_backup "${F}" 2026-04-02 BACKUP_KEEP_DAYS=1
check_not "归档关着时，含最后一份归档库的旧目录照常轮转" test -d "${F}/backups/2026-04-01"

# 升级前的归档库备份没有压缩：同样算「七天之内有过一份」。
E="${WORK}/e"
make_fixture "${E}"
mkdir -p "${E}/backups/2026-04-01"
cp "${E}/market.db" "${E}/backups/2026-04-01/${ARCHIVE}"
check "旧格式的归档库备份在七天之内时成功" run_with_archive "${E}" 2026-04-03
check_not "认得旧格式，不重复备份" test -e "${E}/backups/2026-04-03/${ARCHIVE}.gz"

# ---------------------------------------------------------------- 失败与配置错误
C="${WORK}/c"
make_fixture "${C}"
rm -f "${C}/${ARCHIVE}" "${C}/${ARCHIVE}-wal" "${C}/${ARCHIVE}-shm"
check "要求备份但归档库不存在：退出码 1" test "$(exit_code run_with_archive "${C}" 2026-05-01)" = "1"
check "归档库失败不影响其余项" test -s "${C}/backups/2026-05-01/relay.db.gz"
check "日志指出是归档库" sh -c "grep '\"event\":\"db.missing\"' '${C}/log' | grep -q '\"name\":\"relay_archive\"'"

D="${WORK}/d"
make_fixture "${D}"
check "打开了却没给路径：配置错误（2）" test "$(exit_code run_backup "${D}" 2026-05-01 BACKUP_ARCHIVE=1)" = "2"
check "配置错误日志指出变量名" grep -q 'RELAY_ARCHIVE_DB_PATH' "${D}/log"
check "开关写了别的值：配置错误（2）" test "$(exit_code run_with_archive "${D}" 2026-05-01 BACKUP_ARCHIVE=yes)" = "2"
check "归档库路径含单引号：配置错误（2）" \
  test "$(exit_code run_with_archive "${D}" 2026-05-01 "RELAY_ARCHIVE_DB_PATH=${D}/a'b.db")" = "2"
check_not "配置错误时什么都没写" test -e "${D}/backups/2026-05-01"

# ---------------------------------------------------------------- 命名备份（升级前手动留底）
N="${WORK}/n"
make_fixture "${N}"
readonly NAME="pre-upgrade-20261224-1000"
for day in 2026-06-01 2026-06-02; do run_with_archive "${N}" "${day}" BACKUP_KEEP_DAYS=1; done
before="$(ls "${N}/backups")"
check "命名备份成功" run_named "${N}" "${NAME}" BACKUP_KEEP_DAYS=1
check "四个库与块文件都在以名字命名的目录里" \
  test "$(ls "${N}/backups/${NAME}" | tr '\n' ' ')" = "chain.db.gz market.db.gz relay.db.gz squeeze.db.gz "
check_not "命名备份不另建日期目录" test -e "${N}/backups/2026-06-30"
check_not "命名备份不做轮转" logged "${N}" rotate.start
# shellcheck disable=SC2010 # 文件名都是脚本自己生成的，没有特殊字符
check "命名备份不动已有的日期目录" test "$(ls "${N}/backups" | grep -v "^${NAME}\$")" = "${before}"
content="$(cksum "${N}/backups/${NAME}/"* || true)"
check "同名且已有产物：拒绝（2）" test "$(exit_code run_named "${N}" "${NAME}")" = "2"
check "日志说清是重名、不会覆盖" logged "${N}" config.invalid "${NAME}" 不会覆盖
check "拒绝时原来的那份不动" test "$(cksum "${N}/backups/${NAME}/"*)" = "${content}"
mkdir "${N}/backups/empty-one"
check "同名目录是空的：可以用" run_named "${N}" empty-one
check "打开归档时，七天之内有过也照样带上" run_named "${N}" with-archive BACKUP_ARCHIVE=1 "RELAY_ARCHIVE_DB_PATH=${N}/${ARCHIVE}"
check "命名备份里有归档库" test -s "${N}/backups/with-archive/${ARCHIVE}.gz"

mv "${N}/chain.db" "${N}/chain.away"
check "命名备份有一项失败：退出码 1" test "$(exit_code run_named "${N}" partial)" = "1"
for day in 03 04 05; do run_backup "${N}" "2026-06-${day}" BACKUP_KEEP_DAYS=1 || true; done
check "命名备份不能顶替「最后一份」" test -s "${N}/backups/2026-06-02/chain.db.gz"
check "轮转不删命名备份" test -s "${N}/backups/${NAME}/relay.db.gz"
check "命名备份不占保留名额" logged "${N}" rotate.start '"phase":"after"' '"total":"3"'
mv "${N}/chain.away" "${N}/chain.db"
mkdir -p "${N}/fresh"
check "归档的七天间隔不看命名备份" run_with_archive "${N}" 2026-06-20 "BACKUP_DIR=${N}/fresh"
mv "${N}/fresh/2026-06-20" "${N}/fresh/only-named"
run_with_archive "${N}" 2026-06-21 "BACKUP_DIR=${N}/fresh"
check "只有命名备份里有归档库时，定时备份仍然备一份" test -s "${N}/fresh/2026-06-21/${ARCHIVE}.gz"

long="a$(printf '%063d' 0)"
check "64 个字符的名字可用" run_named "${N}" "${long}"
for bad in "" 2026-06-01 Upper 1abc -x .hidden a/b a..b/../c "a b" "${long}0" "$(printf 'abc\n../x')"; do
  check "名字不合规（$(printf '%s' "${bad}" | tr '\n' '~' | cut -c1-20)）：2" test "$(exit_code run_named "${N}" "${bad}")" = "2"
done
BACKUP_ARGS=(one two)
check "多给了参数：2" test "$(exit_code run_backup "${N}" 2026-06-30)" = "2"
BACKUP_ARGS=()

# ---------------------------------------------------------------- 库突然变小：有表、没数据的库照样通过校验
# 服务启动总会建齐表，库被清空后不是空库而是「有表、0 行」；只能靠大小认出来。
Z="${WORK}/z"
make_fixture "${Z}"
fill() { sqlite3 "${Z}/market.db" "CREATE TABLE IF NOT EXISTS big(b BLOB); INSERT INTO big VALUES(randomblob(200000));"; }
drain() { sqlite3 "${Z}/market.db" "DELETE FROM big; VACUUM;"; }
fill
for day in 01 02 03; do run_backup "${Z}" "2026-07-${day}" BACKUP_KEEP_DAYS=3; done
good_bytes="$(wc -c <"${Z}/backups/2026-07-03/market.db.gz" | tr -d ' ')"
drain
check "当天重跑时变小了：不算失败" run_backup "${Z}" 2026-07-03 BACKUP_KEEP_DAYS=3
check "不拿变小的替换当天正常的那份" test "$(wc -c <"${Z}/backups/2026-07-03/market.db.gz" | tr -d ' ')" = "${good_bytes}"
check "没替换时说清楚" logged "${Z}" db.shrunk '"name":"market"' 没有用这次的替换它
check_not "正常的那份不带标记" test -e "${Z}/backups/2026-07-03/market.shrunk"
MARKER="${Z}/backups/2026-07-04/market.shrunk"
check "第二天变小仍是成功" run_backup "${Z}" 2026-07-04 BACKUP_KEEP_DAYS=3
check "变小的那份照样产出" test -s "${Z}/backups/2026-07-04/market.db.gz"
check "标记里写着比较对象的日期与大小" test "$(cat "${MARKER}" 2>/dev/null)" = "2026-07-03 ${good_bytes}"
check_not "没变小的库不带标记" test -e "${Z}/backups/2026-07-04/relay.shrunk"
fill
check "当天重跑、大小恢复时成功" run_backup "${Z}" 2026-07-04 BACKUP_KEEP_DAYS=3
check_not "大小恢复后清掉当天的标记" test -e "${MARKER}"
check "恢复正常的那份换上了" test "$(wc -c <"${Z}/backups/2026-07-04/market.db.gz")" -gt $((good_bytes / 2))
drain
for day in 05 06 07 08 09 10; do run_backup "${Z}" "2026-07-${day}" BACKUP_KEEP_DAYS=3; done
check "过了保留期，缩水前的最后一份仍在" test -s "${Z}/backups/2026-07-04/market.db.gz"
check "日志说明为什么留着" logged "${Z}" rotate.kept 2026-07-04 '"last_copy_of":"market"'
check "每天都还在告警" logged "${Z}" db.shrunk '"previous_day":"2026-07-04"' '"level":"warning"'
check "更早的与带标记的旧目录照常轮转" \
  test "$(ls "${Z}/backups" | tr '\n' ' ')" = "2026-07-04 2026-07-08 2026-07-09 2026-07-10 "
run_named "${Z}" small
check "命名备份只告警" logged "${Z}" db.shrunk '"name":"market"'
check_not "命名备份不落标记" test -e "${Z}/backups/small/market.shrunk"
# 日志给出的命令照抄就能用：拿假的 docker 执行「backup」后面那一段。
run_backup "${Z}" 2026-07-11 BACKUP_KEEP_DAYS=3
mkdir -p "${WORK}/docker"
printf '#!/bin/bash\nwhile [ "$1" != backup ]; do shift; done\nshift\nexec "$@"\n' >"${WORK}/docker/docker"
chmod +x "${WORK}/docker/docker"
accept="$(grep '"event":"db.shrunk"' "${Z}/log" | sed -e 's/.*\(docker compose [^"]*\)".*/\1/' || true)"
check "照抄日志里的命令，认可新的大小" env "PATH=${WORK}/docker:${PATH}" bash -ec "${accept:-false}"
check "认可之后照常备份" run_backup "${Z}" 2026-07-12 BACKUP_KEEP_DAYS=3
check_not "认可之后不再告警" logged "${Z}" db.shrunk
check_not "认可之后，缩水前的那份随即轮转掉" test -d "${Z}/backups/2026-07-04"

# ---------------------------------------------------------------- 订阅码胡椒的指纹
readonly PEPPER_VALUE="test-only-0123456789abcdef0123456789abcdef"
P="${WORK}/p"
make_fixture "${P}"
MARK="${P}/backups/2026-02-01/pepper.fingerprint"
check "没给胡椒时照常成功" run_backup "${P}" 2026-02-01
check "没给胡椒时记一条 info" logged "${P}" pepper.skipped '"level":"info"'
check_not "没给胡椒时不写指纹" test -e "${MARK}"
check "给了胡椒时成功" run_backup "${P}" 2026-02-01 "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
check "指纹是 12 个十六进制字符" grep -Eqx '[0-9a-f]{12}' "${MARK}"
check_not "胡椒不进日志" grep -q "${PEPPER_VALUE}" "${P}/log"
check_not "胡椒不进备份目录" grep -rq "${PEPPER_VALUE}" "${P}/backups"
first="$(cat "${MARK}" 2>/dev/null || true)"
# 命令行参数同机的人用 ps 就能看到：记下 python3 收到的全部参数来查。
# 转调时用解释器的真实路径：PATH 里的 python3 可能是会再按 PATH 查找的垫片，会与这里互相调用个没完。
mkdir -p "${WORK}/spy"
printf '#!/bin/sh\nprintf "%%s\\n" "$@" >>"%s/args"\nexec "%s" "$@"\n' "${WORK}/spy" \
  "$(python3 -c 'import sys; print(sys.executable)')" >"${WORK}/spy/python3"
chmod +x "${WORK}/spy/python3"
run_backup "${P}" 2026-02-01 "RELAY_CODE_PEPPER=${PEPPER_VALUE}" "PATH=${WORK}/spy:${PATH}"
check "算指纹时确实经过了 python3" test -s "${WORK}/spy/args"
check_not "胡椒不出现在命令行参数里" grep -q "${PEPPER_VALUE}" "${WORK}/spy/args"
NEXT="${P}/backups/2026-02-02/pepper.fingerprint"
run_backup "${P}" 2026-02-02 "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
check "同一个胡椒指纹不变" test -n "${first}" -a "$(cat "${NEXT}" 2>/dev/null)" = "${first}"
run_backup "${P}" 2026-02-02 "RELAY_CODE_PEPPER=${PEPPER_VALUE}x"
check_not "换了胡椒指纹就变" test "$(cat "${NEXT}" 2>/dev/null)" = "${first}"
run_backup "${P}" 2026-02-01
check_not "重跑时没给胡椒：不留可能对不上新库的旧指纹" test -e "${MARK}"
# 换了胡椒又清空了库（重新部署）的当天重跑：留下的是早先那份库，指纹也得是早先的。
sqlite3 "${P}/relay.db" "CREATE TABLE big(b BLOB); INSERT INTO big VALUES(randomblob(200000));"
PAIRED="${P}/backups/2026-02-03/pepper.fingerprint"
run_backup "${P}" 2026-02-03 "RELAY_CODE_PEPPER=${PEPPER_VALUE}"
sqlite3 "${P}/relay.db" "DELETE FROM big; VACUUM;"
run_backup "${P}" 2026-02-03 "RELAY_CODE_PEPPER=${PEPPER_VALUE}x"
check "保留早先的中继库时，指纹不改" test "$(cat "${PAIRED}")" = "${first}"
run_backup "${P}" 2026-02-03
check "没给胡椒时也不删它的指纹" test "$(cat "${PAIRED}" 2>/dev/null)" = "${first}"

# ---------------------------------------------------------------- 中途被终止
# 信号要发给脚本的主进程：run_backup 把它的 pid 记在 <根目录>/pid。清理时再来一次信号，也得清理完。
S="${WORK}/s"
make_fixture "${S}"
mkdir -p "${WORK}/kill"
printf '#!/bin/sh\nkill -TERM "$(cat "%s/pid")"\nexec "%s" "$@"\n' "${S}" "$(command -v gzip)" >"${WORK}/kill/gzip"
printf '#!/bin/sh\necho again >>"%s/again"\nkill -TERM "$(cat "%s/pid")"\nexec "%s" "$@"\n' "${S}" "${S}" "$(command -v rm)" \
  >"${WORK}/kill/rm"
chmod +x "${WORK}/kill/gzip" "${WORK}/kill/rm"
check "备份到一半被终止：退出码 1" test "$(exit_code run_backup "${S}" 2026-06-01 "PATH=${WORK}/kill:${PATH}")" = "1"
check "清理期间确实又收到过信号" test -s "${S}/again"
check "临时目录与当天的空目录都清掉了" test -z "$(ls -A "${S}/backups")"

finish
