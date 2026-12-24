#!/usr/bin/env bash
# ops/backup.sh 写的状态文件（P5，BACKUP_STATUS_PATH）：中继的运维告警靠它知道备份成没成。
# 成功、部分失败、库变小、一开头就失败、中途被终止都要写；写不进去不影响备份本身的退出码。
# 不依赖 Docker，只需要 bash、sqlite3 与 python3。用法：bash ops/tests/test_p5_backup_status.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p5-backup-test.XXXXXX")"
trap 'chmod -R u+rwX "${WORK}"; rm -rf "${WORK}"' EXIT

make_fixture() {
  # make_fixture <目录>：四个库各有几百行数据。
  local root="$1" name
  mkdir -p "${root}/relay/blocks" "${root}/backups"
  for name in relay squeeze market chain; do
    sqlite3 "${root}/${name}.db" "CREATE TABLE t(v TEXT);
      WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 400)
      INSERT INTO t SELECT hex(randomblob(32)) FROM n;" >/dev/null
  done
}

run_backup() {
  # run_backup <根目录> <日期> [KEY=VALUE ...] [-- 传给 backup.sh 的参数]；日志落到 <根目录>/log。
  local root="$1" day="$2" vars=()
  shift 2
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    vars+=("$1")
    shift
  done
  if [ "$#" -gt 0 ]; then shift; fi
  env -u BACKUP_ARCHIVE -u RELAY_ARCHIVE_DB_PATH -u RELAY_CODE_PEPPER -u BACKUP_STATUS_PATH \
    RELAY_DB_PATH="${root}/relay.db" SQUEEZE_DB_PATH="${root}/squeeze.db" \
    MARKET_DB_PATH="${root}/market.db" CHAIN_DB_PATH="${root}/chain.db" \
    RELAY_BLOCKS_DIR="${root}/relay/blocks" BACKUP_DIR="${root}/backups" \
    BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=5000 BACKUP_DATE="${day}" \
    BACKUP_STATUS_PATH="${root}/relay/backup.status.json" ${vars[@]+"${vars[@]}"} \
    bash "${OPS_DIR}/backup.sh" "$@" 2>"${root}/log"
}

exit_code() {
  # exit_code <命令...>：打印命令的退出码，自己总是成功。
  local rc=0
  "$@" >/dev/null 2>&1 || rc=$?
  printf '%d' "${rc}"
}

status_ok() {
  # status_ok <根目录> <python 表达式>：st 是状态文件的内容，now 是此刻的毫秒。
  python3 - "$1/relay/backup.status.json" "$2" <<'PY'
import json
import sys
import time

with open(sys.argv[1], encoding="utf-8") as fh:
    st = json.load(fh)
now = time.time() * 1000
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

logged() {
  # logged <根目录> <事件>
  grep -q "\"event\":\"$2\"" "$1/log"
}

# ---------------------------------------------------------------- 成功
A="${WORK}/a"
make_fixture "${A}"
check "备份成功" run_backup "${A}" 2026-03-01
check "状态文件写明成功" \
  status_ok "${A}" "(st['ok'], st['failures'], st['shrunk']) == (True, 0, [])"
check "完成时刻是现在（毫秒）" status_ok "${A}" "0 <= now - st['finished_ms'] < 60_000"
check "上次成功就是这次" status_ok "${A}" "st['last_ok_ms'] == st['finished_ms']"
check "没有留下临时文件" test "$(find "${A}/relay" -maxdepth 1 -name 'backup.status.json*' | wc -l | tr -d ' ')" = 1

# 中继用的正是这几个字段：两边各改各的会让告警读不懂。
if [ -x "${P4_PYTHON}" ]; then
  check "中继读得懂这份文件" env LOG_LEVEL=CRITICAL "${P4_PYTHON}" -c '
import sys
from pathlib import Path
from relay.opsalert.backup import read_backup_status
st = read_backup_status(Path(sys.argv[1]))
sys.exit(0 if (st.state, st.ok, st.last_ok_ms) == ("present", True, st.finished_ms) else 1)
' "${A}/relay/backup.status.json"
else
  printf '跳过：没有 %s，未核对中继能否读懂状态文件\n' "${P4_PYTHON}"
fi

# ---------------------------------------------------------------- 失败与变小
cp "${A}/relay/backup.status.json" "${WORK}/first.json"
mv "${A}/market.db" "${A}/market.gone"
rm "${A}/chain.db"
check "少了两个库时退出码是 1" test "$(exit_code run_backup "${A}" 2026-03-02)" = 1
check "写明失败了几项" status_ok "${A}" "(st['ok'], st['failures']) == (False, 2)"
check "失败时仍记得上次成功是什么时候" \
  status_ok "${A}" "st['last_ok_ms'] == json.load(open('${WORK}/first.json'))['finished_ms'] <= st['finished_ms']"

B="${WORK}/b"
make_fixture "${B}"
run_backup "${B}" 2026-03-01
sqlite3 "${B}/market.db" "DELETE FROM t; VACUUM;"
check "库被清空后备份照常完成" run_backup "${B}" 2026-03-02
check "写明哪个库变小了" status_ok "${B}" "(st['ok'], st['shrunk']) == (True, ['market'])"
sqlite3 "${B}/squeeze.db" "DELETE FROM t; VACUUM;"
run_backup "${B}" 2026-03-03
check "没有认可之前每次都写，几个都列出来" status_ok "${B}" "st['shrunk'] == ['squeeze', 'market']"

# ---------------------------------------------------------------- 一开头就失败、中途被终止
check "配置错误时退出码不变" test "$(exit_code run_backup "${B}" 2026-03-04 BACKUP_KEEP_DAYS=zero)" = 2
check "配置错误也算失败" status_ok "${B}" "st['ok'] is False and st['failures'] >= 1 and st['last_ok_ms']"
run_backup "${B}" 2026-03-05
chmod 0500 "${B}/backups"
if [ "$(id -u)" -ne 0 ]; then
  check "备份目录写不了时退出码是 1" test "$(exit_code run_backup "${B}" 2026-03-06)" = 1
  check "备份目录写不了也算失败" status_ok "${B}" "st['ok'] is False"
fi
chmod 0700 "${B}/backups"

# 被终止：sqlite3 换成一个卡住的，等它开始后给备份脚本发 TERM。
mkdir -p "${WORK}/stuck"
printf '#!/bin/sh\ntouch "%s/stuck/started"\nexec sleep 30\n' "${WORK}" >"${WORK}/stuck/sqlite3"
chmod +x "${WORK}/stuck/sqlite3"
run_backup "${B}" 2026-03-07
check "终止之前是成功的" status_ok "${B}" "st['ok'] is True"
interrupted() {
  # 单独起一个进程组再整组终止：停容器时脚本与它的子进程都会收到信号。
  python3 - "${OPS_DIR}/backup.sh" "${WORK}/stuck/started" <<'PY'
import os
import pathlib
import signal
import subprocess
import sys
import time

child = subprocess.Popen(["bash", sys.argv[1]], start_new_session=True, stderr=subprocess.DEVNULL)
deadline = time.monotonic() + 20
while not pathlib.Path(sys.argv[2]).exists() and time.monotonic() < deadline:
    time.sleep(0.05)
os.killpg(child.pid, signal.SIGTERM)
sys.exit(0 if child.wait(20) == 1 else 1)
PY
}
export -f interrupted
check "中途收到 TERM 时以 1 退出" env PATH="${WORK}/stuck:${PATH}" OPS_DIR="${OPS_DIR}" WORK="${WORK}" \
  RELAY_DB_PATH="${B}/relay.db" SQUEEZE_DB_PATH="${B}/squeeze.db" MARKET_DB_PATH="${B}/market.db" \
  CHAIN_DB_PATH="${B}/chain.db" RELAY_BLOCKS_DIR="${B}/relay/blocks" BACKUP_DIR="${B}/backups" \
  BACKUP_KEEP_DAYS=30 BACKUP_SQLITE_TIMEOUT_MS=5000 BACKUP_DATE=2026-03-08 \
  BACKUP_STATUS_PATH="${B}/relay/backup.status.json" bash -c interrupted
check "被终止也算失败" status_ok "${B}" "st['ok'] is False and st['failures'] >= 1"

# ---------------------------------------------------------------- 命名备份、没有设置、写不进去
cp "${B}/relay/backup.status.json" "${WORK}/before.json"
check "命名备份成功" run_backup "${B}" 2026-03-09 -- before-upgrade
check "命名备份不动状态文件：它不能冒充每天的备份" cmp -s "${B}/relay/backup.status.json" "${WORK}/before.json"

C="${WORK}/c"
make_fixture "${C}"
check "没有设置路径时照常备份" run_backup "${C}" 2026-03-01 BACKUP_STATUS_PATH=
check_not "没有设置路径时不写状态文件" test -e "${C}/relay/backup.status.json"
check "目录不存在时备份仍然成功" run_backup "${C}" 2026-03-02 "BACKUP_STATUS_PATH=${C}/missing/status.json"
check "写不进去时有日志" logged "${C}" status.write_failed
check "写不进去时失败的退出码也不变" \
  test "$(exit_code run_backup "${C}" 2026-03-03 "BACKUP_STATUS_PATH=${C}/missing/status.json" "CHAIN_DB_PATH=${C}/none.db")" = 1
printf 'not json' >"${C}/relay/backup.status.json"
check "旧文件读不懂时照常覆盖" run_backup "${C}" 2026-03-04
check "覆盖后的内容完整" status_ok "${C}" "st['ok'] is True"
printf '{"finished_ms":1,"ok":false}' >"${C}/relay/backup.status.json"
check "旧文件里没有上次成功的时刻" test "$(exit_code run_backup "${C}" 2026-03-05 "CHAIN_DB_PATH=${C}/none.db")" = 1
check "从未成功过写成 null" status_ok "${C}" "st['last_ok_ms'] is None"

finish
