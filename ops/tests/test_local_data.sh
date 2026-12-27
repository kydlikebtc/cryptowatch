#!/usr/bin/env bash
# ops/local-data.sh 的黑盒测试：临时仓库副本里真的备份、真的恢复；不碰本机的数据，不连外网。
# 用法：bash ops/tests/test_local_data.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/local-data-test.XXXXXX")" && pwd -P)"
trap 'rm -rf "${WORK:?}"' EXIT
readonly REPO="${WORK}/repo & co" # 路径里带空格与 &
readonly PEPPER_VALUE="test-only-0123456789abcdef0123456789abcdef"

PY="${P4_PYTHON}"
if [ ! -x "${PY}" ]; then PY="$(command -v python3)"; fi

mkdir -p "${REPO}/ops" "${REPO}/data/relay/blocks" "${REPO}/.venv/bin"
cp "${OPS_DIR}/local-data.sh" "${OPS_DIR}/backup.sh" "${OPS_DIR}/restore.sh" "${OPS_DIR}/backup-lib.sh" "${REPO}/ops/"
# 胡椒指纹要用 python3：必须是虚拟环境里的这个，launchd 的 PATH 里没有别的可用。
cat >"${REPO}/.venv/bin/python3" <<STUB
#!/usr/bin/env bash
: >"${WORK}/venv-python-used"
exec "${PY}" "\$@"
STUB
chmod +x "${REPO}/.venv/bin/python3"

write_env() {
  printf '%s\n' "RELAY_CODE_PEPPER=${PEPPER_VALUE}" 'RELAY_INGEST_SECRET=ingest-secret-value' 'RELAY_DATA_DIR=data/relay' "$@" >"${REPO}/.env.dev"
}
set_rows() {
  # set_rows <值>：四个库都只剩一行该值，块文件也换成它。
  local name
  for name in relay squeeze market chain; do
    sqlite3 "${REPO}/data/${name}.db" "CREATE TABLE IF NOT EXISTS t(v TEXT); DELETE FROM t; INSERT INTO t VALUES('$1');"
  done
  printf '{"v":"%s"}' "$1" >"${REPO}/data/relay/blocks/core.json"
}
value() { sqlite3 "${REPO}/data/$1.db" "SELECT v FROM t"; }
local_data() {
  # local_data <参数…>：像 launchd 那样只给最少的环境变量，从别的目录起；另加的变量用 EXTRA 给。日期写死，免得跑到一半换了天。
  (cd / && env -i HOME="${WORK}" PATH="/usr/bin:/bin:/usr/sbin:/sbin" BACKUP_DATE=2026-01-20 ${EXTRA:+"${EXTRA}"} \
    "${REPO}/ops/local-data.sh" "$@") >"${WORK}/out" 2>&1
}
with() {
  local pair="$1"
  shift
  (
    export "${pair?}"
    "$@"
  )
}
out_has() { grep -qF -- "$1" "${WORK}/out"; }
exit_code() {
  local code=0
  "$@" || code=$?
  printf '%s' "${code}"
}
days() { find "${REPO}/data/backup" -mindepth 1 -maxdepth 1 -type d -name '20*' -exec basename {} \; | LC_ALL=C sort; }

# ---------------------------------------------------------------- 用法与配置
set_rows old
check "不带参数：退出码 2" same "$(exit_code local_data)" "2"
check "不认识的子命令：退出码 2" same "$(exit_code local_data erase)" "2"
check "没有 .env.dev：退出码 2" same "$(exit_code local_data backup)" "2"
check "说明先跑 make setup" out_has "make setup"
write_env 'MARKET_DB_URL=postgres://u:hidden@host/db'
check "认不出的库地址：退出码 2" same "$(exit_code local_data backup)" "2"
check "点名是哪个变量" out_has "MARKET_DB_URL"
check_not "不打印地址（里面可能有口令）" out_has "hidden"
check "什么都没写" test ! -e "${REPO}/data/backup"

# ---------------------------------------------------------------- 备份
write_env
check "备份成功" local_data backup
day="$(days)"
for name in relay squeeze market chain; do
  check "有 ${name}" test -s "${REPO}/data/backup/${day}/${name}.db.gz"
done
check "有块文件" test -s "${REPO}/data/backup/${day}/blocks.tar.gz"
check "有胡椒指纹" test -s "${REPO}/data/backup/${day}/pepper.fingerprint"
check "用的是虚拟环境里的 python3" test -e "${WORK}/venv-python-used"
check "没有把可选的库也备份上" test ! -e "${REPO}/data/backup/${day}/relay_archive.db.gz"
check_not "胡椒不进日志" out_has "${PEPPER_VALUE}"
check "结果写在中继能读到的地方" grep -q '"ok":true' "${REPO}/data/relay/backup.status.json"
check "备份目录只有自己读得了" same "$(find "${REPO}/data/backup" -maxdepth 1 -name '20*' -perm 700 | wc -l | tr -d ' ')" "1"

for old in 01 02 03 04 05 06 07 08 09; do cp -R "${REPO}/data/backup/${day}" "${REPO}/data/backup/2026-01-${old}"; done
check "再备份一次" local_data backup
check "默认留 7 天的" same "$(days | wc -l | tr -d ' ')" "7"
check "删的是最旧的几天" same "$(days | head -n 1)" "2026-01-04"
write_env BACKUP_DIR=elsewhere/copies BACKUP_STATUS_PATH=elsewhere/result.json "CHAIN_DB_URL='sqlite:///${REPO}/data/chain.db'"
mkdir -p "${REPO}/elsewhere"
check "换个地方放，库地址写绝对路径" local_data backup
check "写到了指定的目录" test -s "${REPO}/elsewhere/copies/${day}/chain.db.gz"
check "结果也写到指定的文件" test -s "${REPO}/elsewhere/result.json"
sqlite3 "${REPO}/data/relay_archive.db" "CREATE TABLE t(v TEXT)"
write_env BACKUP_ARCHIVE=1 BACKUP_AFTER_COMMAND="'printf \"secret=[%s%s]\\n\" \"\${RELAY_INGEST_SECRET:-}\" \"\${RELAY_CODE_PEPPER:-}\"'"
check "可选的库与收尾命令照 .env.dev 来" local_data backup
check "归档库也备份了" test -s "${REPO}/data/backup/${day}/relay_archive.db.gz"
check "收尾命令执行了，拿不到密钥" out_has "secret=[]"
write_env
mv "${REPO}/data/chain.db" "${REPO}/data/chain.moved"
check "缺一个库：退出码 1" same "$(exit_code local_data backup)" "1"
check "结果记成没有成功" grep -q '"ok":false' "${REPO}/data/relay/backup.status.json"
mv "${REPO}/data/chain.moved" "${REPO}/data/chain.db"

# 盘没插上之类：目录建不出来也要留下「没有成功」，不能让人以为备份还好好的。
write_env BACKUP_DIR=.env.dev/copies
printf '{"finished_ms":1,"ok":true,"failures":0,"shrunk":[],"last_ok_ms":1}' >"${REPO}/data/relay/backup.status.json"
check "备份目录建不出来：退出码 1" same "$(exit_code local_data backup)" "1"
check "也记成没有成功" grep -q '"ok":false' "${REPO}/data/relay/backup.status.json"
# RELAY_DATA_DIR 没设时中继把块写在 data/blocks。
mkdir -p "${REPO}/data/blocks"
printf '{}' >"${REPO}/data/blocks/core.json"
write_env RELAY_DATA_DIR= BACKUP_DIR=elsewhere/no-data-dir
check "没设 RELAY_DATA_DIR 也能备份" local_data backup
check "块文件照样在里面" test -s "${REPO}/elsewhere/no-data-dir/${day}/blocks.tar.gz"
check "结果写在中继的数据目录" grep -q '"ok":true' "${REPO}/data/backup.status.json"
write_env

# ---------------------------------------------------------------- 恢复
check "升级前另存一份" local_data backup pre-upgrade
set_rows new
check "列出备份" local_data restore
check "清单里有刚才那份" out_has "pre-upgrade"
check "清单末行给的是本机的命令" out_has "恢复：ops/local-data.sh restore <日期或名字>"
check "列清单不改数据" same "$(value market)" "new"
check "没有这一份时失败" same "$(exit_code local_data restore 2020-01-01)" "1"
check "提示的是本机的命令" out_has "ops/local-data.sh restore"
check_not "不提 docker" out_has "docker"
printf 'RELAY_CODE_PEPPER=another-%s\nRELAY_DATA_DIR=data/relay\n' "${PEPPER_VALUE}" >"${REPO}/.env.dev"
check "胡椒换过：不恢复中继" same "$(exit_code local_data restore pre-upgrade relay)" "1"
check "说的是本机的配置文件" out_has "放回原来的 .env.dev"
write_env
if [ "$(id -u)" -ne 0 ]; then
  chmod 0400 "${REPO}/data/market.db"
  check "库文件写不了：不恢复" same "$(exit_code local_data restore pre-upgrade market)" "1"
  check "应有的属主是自己" out_has "属主应为 $(id -u)"
  chmod 0600 "${REPO}/data/market.db"
fi

# 还开着库的进程（服务没停）：拒绝恢复。
"${PY}" - "${REPO}/data/market.db" "${WORK}/holding" <<'PY' &
import pathlib, sqlite3, sys, time
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL")
db.execute("INSERT INTO t VALUES('held')")
pathlib.Path(sys.argv[2]).touch()
time.sleep(60)
PY
holder=$!
for _ in $(seq 100); do [ -e "${WORK}/holding" ] && break || sleep 0.1; done
check "服务没停时不恢复" same "$(exit_code local_data restore pre-upgrade)" "1"
check "说明先停服务" out_has "make services-stop"
kill "${holder}" 2>/dev/null || true
wait "${holder}" 2>/dev/null || true
check "没有动数据" same "$(value chain)" "new"

check "只恢复一个" local_data restore pre-upgrade market
check "market 回到旧的" same "$(value market)" "old"
check "别的没动" same "$(value chain)" "new"
check "恢复全部" with EXTRA=RESTORE_FORCE=1 local_data restore pre-upgrade
check "都回到旧的" same "$(value relay)$(value squeeze)$(value chain)$(cat "${REPO}/data/relay/blocks/core.json")" 'oldoldold{"v":"old"}'
check "提示怎么起服务" out_has "make services-start"
check "回滚看的是本机那一节" out_has "本机常驻"
check_not "仍然不提 docker" out_has "docker"
check "原来的库改名留着" test -n "$(find "${REPO}/data" -maxdepth 1 -name 'chain.db.before-restore-*')"

# ---------------------------------------------------------------- Makefile
MAKE_BIN="${MAKE_BIN:-make}"
if command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  while IFS='|' read -r target expected; do
    # shellcheck disable=SC2086 # 按空格拆成目标与变量
    line="$(env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory -n \
      ENV_FILE="${REPO}/.env.dev" ${target} | tail -n 1 | sed 's/ *$//')"
    check "make ${target}" same "${line}" "ops/local-data.sh ${expected}"
  done <<'ROWS'
services-backup|backup
services-backup BACKUP=pre-upgrade|backup pre-upgrade
services-restore|restore
services-restore SERVICE=market|restore
services-restore BACKUP=2026-01-05|restore 2026-01-05
services-restore BACKUP=2026-01-05 SERVICE=market|restore 2026-01-05 market
ROWS
fi

finish
