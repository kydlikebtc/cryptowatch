#!/usr/bin/env bash
# ops/services.py 与 ops/run-service.sh 的黑盒测试：假 launchctl、假 ps，临时的家目录与仓库副本，不碰本机真正的后台任务。
# 用法：bash ops/tests/test_services.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/services-test.XXXXXX")" && pwd -P)"
trap 'rm -rf "${WORK:?}"' EXIT
readonly REPO="${WORK}/repo & co" # 路径里带空格与 &：plist 是 XML，要转义对
readonly AGENTS="${WORK}/user/Library/LaunchAgents"
readonly STATE="${WORK}/state"
readonly CALLS="${WORK}/calls"
readonly NAMES="relay market chain squeeze"

PY="${P4_PYTHON}"
if [ ! -x "${PY}" ]; then PY="$(command -v python3)"; fi

mkdir -p "${REPO}/ops" "${REPO}/.venv/bin" "${REPO}/web/dist" "${REPO}/data" "${WORK}/bin" "${WORK}/user" "${STATE}"
cp "${OPS_DIR}/services.py" "${OPS_DIR}/run-service.sh" "${REPO}/ops/"
printf '<html></html>\n' >"${REPO}/web/dist/index.html"

# 假的服务进程：把参数与关心的变量写到标准输出（run-service.sh 会把它接到日志里）。
cat >"${REPO}/.venv/bin/python" <<'STUB'
#!/usr/bin/env bash
printf 'args=%s host=%s static=%s admin=%s marker=%s cwd=%s pid=%s\n' "$*" "${RELAY_PUBLIC_HOST:-}" \
  "${RELAY_STATIC_DIR:-}" "${RELAY_ADMIN_STATIC_DIR:-}" "${MARKER:-}" "$(pwd)" "$$"
printf 'to stderr\n' >&2
exit "${FAKE_EXIT:-0}"
STUB

# 假 launchctl：状态目录里有同名文件就算已加载，内容是进程号（空 = 起不来）。STUCK 里的任务停不下来。
cat >"${WORK}/bin/launchctl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"${CALLS}"
label="${2##*/}"
case "$1" in
print)
  [ -f "${STATE}/${label}" ] || { printf 'Could not find service\n' >&2; exit 113; }
  pid="$(cat "${STATE}/${label}")"
  printf '%s = {\n\tactive count = 1\n' "$2"
  if [ -n "${pid}" ]; then printf '\tstate = running\n'; else printf '\tstate = spawn scheduled\n'; fi
  printf '\truns = 3\n'
  if [ -n "${pid}" ]; then printf '\tpid = %s\n' "${pid}"; fi
  printf '\t%s\n' "${LAST:-last exit code = 70}"
  printf '\tspawn type = interactive\n\tsub = {\n\t\tpid = 999999\n\t}\n}\n'
  ;;
bootstrap)
  label="$(basename "$3" .plist)"
  if [ "${label}" = "crypto-desk.${REFUSED:-none}" ]; then printf 'Bootstrap failed: 5\n' >&2; exit 5; fi
  # FLAKY：头一次被拒绝，再试就成（刚停完就加载时会这样）。
  if [ "${label}" = "crypto-desk.${FLAKY:-none}" ] && [ ! -f "${CALLS}.flaky" ]; then : >"${CALLS}.flaky"; exit 5; fi
  if [ "${label}" = "crypto-desk.${BROKEN:-none}" ]; then : >"${STATE}/${label}"; else printf '4242' >"${STATE}/${label}"; fi
  ;;
bootout)
  [ -f "${STATE}/${label}" ] || exit 3
  if [ "${label}" != "crypto-desk.${STUCK:-none}" ]; then rm "${STATE:?}/${label:?}"; fi
  ;;
esac
STUB
cat >"${WORK}/bin/ps" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "  1 /sbin/launchd" " 77 grep -m market run x" "${FAKE_PS:-}"
STUB
chmod +x "${WORK}/bin/"* "${REPO}/.venv/bin/python"

write_env() { printf '%s\n' 'MARKER="从 env 来"' 'CHAIN_MARKET_DB_URL=sqlite:///data/market.db' "$@" >"${REPO}/.env.dev"; }
svc() {
  # svc <子命令…>：输出落到 ${WORK}/out；不继承本机的代理变量，要试时用 PROXY_FOR_TEST 给。
  : >"${CALLS}"
  env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY -u all_proxy \
    ${PROXY_FOR_TEST:+"https_proxy=${PROXY_FOR_TEST}"} HOME="${WORK}/user" PATH="${WORK}/bin:${PATH}" \
    CALLS="${CALLS}" STATE="${STATE}" CRYPTO_DESK_WAIT_S=0.3 "${PY}" "${FROM:-${REPO}}/ops/services.py" "$@" >"${WORK}/out" 2>&1
}
with() {
  # with <变量=值> <命令…>：只在这一条命令里带上这个变量。
  local pair="$1"
  shift
  (
    export "${pair?}"
    "$@"
  )
}
out_has() { grep -qF -- "$1" "${WORK}/out"; }
loaded() {
  local name
  for name in "$@"; do test -f "${STATE}/crypto-desk.${name}" || return 1; done
}
none_loaded() { test -z "$(ls "${STATE}")"; }
order_of() { { grep "^$1 " "${CALLS}" || true; } | grep -oE 'crypto-desk\.[a-z]+' | cut -d. -f2 | tr '\n' ' '; }
plist() {
  # plist <任务> <Python 表达式，p 是解析出来的字典、root 是仓库根>：表达式为真则成功。
  "${PY}" - "${AGENTS}/crypto-desk.$1.plist" "${REPO}" "$2" <<'PY'
import plistlib, sys
p = plistlib.load(open(sys.argv[1], "rb"))
root = sys.argv[2]
sys.exit(0 if eval(sys.argv[3]) else 1)
PY
}

# ---------------------------------------------------------------- 安装前的检查
check_not "没有 .env.dev 时不安装" svc install
check "说明先跑 make setup" out_has "make setup"
check "什么都没写" test ! -e "${AGENTS}"
write_env
for process in "relay serve" "market run" "chain run" "squeeze run"; do
  check_not "手动起的 ${process%% *} 在跑时不安装" with "FAKE_PS= 555 /x/Python -m ${process}" svc install
  check "说出是 ${process%% *} 的哪个进程" out_has "${process%% *}（进程 555）"
done
check "没有动后台任务" none_loaded

# ---------------------------------------------------------------- 安装
check "安装成功" svc install
# shellcheck disable=SC2086 # 按空格拆成多个名字
check "四个服务与日志任务都已加载" loaded ${NAMES} logs
check "中继最先起" same "$(order_of bootstrap)" "relay market chain squeeze logs "
check_not "没有代理时不提代理" out_has "代理"
for name in ${NAMES}; do
  check "${name}：由 run-service.sh 启动" plist "${name}" "p['ProgramArguments'] == [root + '/ops/run-service.sh', '${name}']"
  check "${name}：登录即起、退出就拉起" plist "${name}" "p['RunAtLoad'] is True and p['KeepAlive'] is True"
  check "${name}：收尾给足 60 秒" plist "${name}" "p['ExitTimeOut'] == 60"
  check "${name}：不限流，文件句柄够用" plist "${name}" "p['ProcessType'] == 'Interactive' and p['SoftResourceLimits']['NumberOfFiles'] >= 4096"
  check "${name}：plist 里没有环境变量" plist "${name}" "'EnvironmentVariables' not in p"
done
check "日志任务每天一次、不常驻" plist logs "'KeepAlive' not in p and set(p['StartCalendarInterval']) == {'Hour', 'Minute'}"
check "日志任务跑的是 rotate-logs，出错能查到" plist logs "p['ProgramArguments'] == [root + '/.venv/bin/python', root + '/ops/services.py', 'rotate-logs'] and p['StandardErrorPath'] == root + '/data/services.log'"
check "说明装的是哪一份仓库" out_has "${REPO}"
check "重装：先停再起" svc install
# shellcheck disable=SC2086
check "重装后都在" loaded ${NAMES} logs
check "重装停的是原来的五个" same "$(order_of bootout | wc -w | tr -d ' ')" "5"

check_not "一个加载不了时报错" with REFUSED=relay svc install
check "其余的照样起来" loaded market chain squeeze logs
check "带上 launchctl 的原话" out_has "Bootstrap failed: 5"
check_not "一个停不下来时不往下装" with STUCK=chain svc install
check "已经停掉的起回来了" loaded chain squeeze logs
check "再装一次就齐了" svc install
check "偶尔被拒绝会再试" with FLAKY=market svc install
# shellcheck disable=SC2086
check "再试之后都在" loaded ${NAMES} logs

# 任务名全机唯一：另一份仓库不能不声不响把正在跑的换走。
readonly OTHER="${WORK}/other"
mkdir -p "${OTHER}"
cp -R "${REPO}/ops" "${REPO}/.venv" "${REPO}/web" "${REPO}/.env.dev" "${OTHER}/"
for command in install uninstall stop restart; do
  check_not "从另一份仓库 ${command} 会被拒绝" with "FROM=${OTHER}" svc "${command}"
  check "${command}：说出是从哪装的" out_has "${REPO}"
  check "${command}：没有动后台任务" test -z "$(order_of bootout)$(order_of bootstrap)"
done
mv "${REPO}/ops/run-service.sh" "${REPO}/ops/moved"
check "原来那份挪走了就可以在这里装" with "FROM=${OTHER}" svc install
check "换成了这一份" plist market "p['ProgramArguments'][0] == '${OTHER}/ops/run-service.sh'"
check "收拾" with "FROM=${OTHER}" svc uninstall
mv "${REPO}/ops/moved" "${REPO}/ops/run-service.sh"
check "装回来" svc install

# 终端里有代理、.env.dev 里没有：launchd 起的程序拿不到，要提醒；不把代理地址打印出来（可能带口令）。
check "终端有代理而 .env.dev 没有：仍能安装" with "PROXY_FOR_TEST=http://u:hidden@127.0.0.1:9" svc install
check "提醒缺哪几个变量" out_has "MARKET_HTTP_PROXY、CHAIN_HTTP_PROXY、SQUEEZE_HTTP_PROXY"
check_not "不打印代理地址" out_has "hidden"
printf 'MARKER=x\n' >"${REPO}/.env.dev"
check "缺 CHAIN_MARKET_DB_URL 时仍能安装" svc install
check "点名缺的变量" out_has "CHAIN_MARKET_DB_URL"
write_env

# ---------------------------------------------------------------- 状态、停、起
check "都在跑时 status 成功" svc status
check "status 给出进程号" out_has "pid 4242"
check "status 给出上次退出码" out_has "70"
check_not "不把嵌套字段当成进程号" out_has "999999"
check "被信号结束的" with "LAST=last terminating signal = Killed: 9" svc status
check "说出是什么信号" out_has "上次被信号结束：Killed: 9"
check "被系统结束的" with "LAST=last exit reason = JETSAM" svc status
check "说出是什么原因" out_has "上次被系统结束：JETSAM"
check "还没结束过的" with "LAST=last exit code = (never exited)" svc status
check_not "不显示英文原文" out_has "never exited"
check "只停一个" svc stop market
check_not "market 已停" loaded market
check "其余还在" loaded relay chain squeeze logs
check_not "有停着的服务时 status 失败" svc status
check "status 说明没在运行" out_has "已停"
check "停全部" svc stop
check "停的时候中继最后" same "$(order_of bootout)" "squeeze chain relay "
check "日志任务不跟着停" loaded logs
check "没在跑时再停一次也成功" svc stop
check "起全部" svc start
# shellcheck disable=SC2086
check "都起来了" loaded ${NAMES}
check "已经在跑的不重起" svc start
check "没有再加载" test -z "$(order_of bootstrap)"
check "重启一个" svc restart chain
check "只重启这一个" same "$(order_of bootstrap)" "chain "
check_not "不认识的服务名" svc restart nope
check_not "停不下来时报错" with STUCK=market svc restart market
check "没有去起第二份" test -z "$(order_of bootstrap)"
check "说明还没停下来" out_has "还没停下来"
check "停止 squeeze" svc stop squeeze
check_not "起来就退出时报错" with BROKEN=squeeze svc start squeeze
check "指给对应的日志" out_has "data/squeeze.log"
check "收拾" svc stop squeeze
check_not "launchctl 报错时失败" with REFUSED=squeeze svc start squeeze
check_not "手动起的在跑时不起第二份" with "FAKE_PS= 556 /x/Python -m squeeze run" svc start squeeze
check "手动起的是别的服务，不拦" with "FAKE_PS= 557 /x/Python -m chain run" svc start squeeze
check "自己管的进程不算手动起的" with "FAKE_PS= 4242 /x/Python -m relay serve" svc restart relay
# 重启先检查再停：检查不通过时一个都不能动，停掉的任务 launchd 不会再拉起来。
check_not "有手动起的在跑时不重启" with "FAKE_PS= 777 /x/Python -m chain run" svc restart
check "没有停任何一个" test -z "$(order_of bootout)"
mv "${REPO}/.env.dev" "${REPO}/env.moved"
check_not "缺 .env.dev 时不重启" svc restart
check "也没有停任何一个" test -z "$(order_of bootout)"
mv "${REPO}/env.moved" "${REPO}/.env.dev"
check_not "重启时一个加载不了" with REFUSED=market svc restart
check "其余的照样起来" loaded relay chain squeeze
check "补起来" svc start

# ---------------------------------------------------------------- 卸载
touch "${AGENTS}/com.example.other.plist"
check "卸载" svc uninstall
check "全部停掉" none_loaded
check "只删自己的 plist" same "$(ls "${AGENTS}")" "com.example.other.plist"
check_not "没安装时不能 start" svc start
check "说明先安装" out_has "make services-install"
check_not "没安装时 status 失败" svc status

# ---------------------------------------------------------------- 启动脚本
run() { env -u RELAY_PUBLIC_HOST -u RELAY_STATIC_DIR -u RELAY_ADMIN_STATIC_DIR "${REPO}/ops/run-service.sh" "$@" >"${WORK}/out" 2>&1; }
log_has() { grep -qF -- "$2" "${REPO}/data/$1.log"; }
printf 'old line\n' >"${REPO}/data/relay.log"
check "起中继" run relay
check "中继用 serve" log_has relay "args=-m relay serve "
check "日志接着写，不覆盖" log_has relay "old line"
check "标准错误也进日志" log_has relay "to stderr"
check "中继默认只听本机" log_has relay "host=127.0.0.1 "
check "构建过的页面由中继提供" log_has relay "static=web/dist "
check "没构建的不设" log_has relay "admin= "
check "在仓库根执行" log_has relay "cwd=${REPO} "
check "变量从 .env.dev 来" log_has relay "marker=从 env 来"
check "记下这次启动" log_has relay '"event":"service_launch"'
# launchd 的停止信号只发给它起的那个进程：脚本必须换成服务本身，进程号不变才算。
launched="$(grep -oE '"pid":[0-9]+' "${REPO}/data/relay.log" | cut -d: -f2)"
check "脚本换成了服务进程本身" log_has relay "pid=${launched:-没有}"
for name in market chain squeeze; do
  check "起 ${name}" run "${name}"
  check "${name} 用 run" log_has "${name}" "args=-m ${name} run "
done
write_env RELAY_PUBLIC_HOST=0.0.0.0 RELAY_STATIC_DIR=elsewhere FAKE_EXIT=70
code=0
run relay || code=$?
check "退出码原样交给 launchd" test "${code}" -eq 70
check "自己填的监听地址与页面目录优先" log_has relay "host=0.0.0.0 static=elsewhere "
mv "${REPO}/.env.dev" "${REPO}/env.moved"
code=0
run market || code=$?
check "没有 .env.dev：退出码 2" test "${code}" -eq 2
check "原因写进日志" log_has market '"event":"service_env_missing"'
code=0
run nope || code=$?
check "不认识的服务名：退出码 2" test "${code}" -eq 2

# ---------------------------------------------------------------- 日志轮换
mkdir -p "${REPO}/data/logs"
head -c 1000 /dev/zero | tr '\0' s >"${REPO}/data/chain.log"
head -c 21000000 /dev/zero | tr '\0' m >"${REPO}/data/market.log"
head -c 21000000 /dev/zero | tr '\0' r >"${REPO}/data/relay.log"
for day in 01 02 03 04 05 06 07 08 09 10 11 12 13 14; do : >"${REPO}/data/logs/market-202601${day}-041000.log.gz"; done
: >"${REPO}/data/logs/market-notes.txt"
exec 9>>"${REPO}/data/market.log" # 模拟还开着文件的服务
check "轮换" svc rotate-logs
printf 'after\n' >&9
exec 9>&-
archives() { find "${REPO}/data/logs" -type f -name "$1" -exec basename {} \; | LC_ALL=C sort; }
check "压缩后的内容完整" same "$(gzip -dc "${REPO}/data/logs/$(archives 'market-*.log.gz' | tail -n 1)" | wc -c | tr -d ' ')" "21000000"
check "服务接着往清空后的文件写" same "$(cat "${REPO}/data/market.log")" "after"
check "每个服务的都轮换" same "$(archives 'relay-*.log.gz' | wc -l | tr -d ' ')" "1"
check "只留最近 14 份" same "$(archives 'market-*.log.gz' | wc -l | tr -d ' ')" "14"
check "删的是最旧的" test ! -e "${REPO}/data/logs/market-20260101-041000.log.gz"
check "不认识的文件不动" test -e "${REPO}/data/logs/market-notes.txt"
check "小日志不动" same "$(wc -c <"${REPO}/data/chain.log" | tr -d ' ')" "1000"
check "没有残留的临时文件" same "$(archives '*tmp*' | wc -l | tr -d ' ')" "0"

# ---------------------------------------------------------------- Makefile
MAKE_BIN="${MAKE_BIN:-make}"
if command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  while IFS='|' read -r target args; do
    line="$(env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory -n UV=uv \
      ENV_FILE="${CALLS}" "${target}" "SERVICE=market chain" | tail -n 1 | sed 's/ *$//')"
    check "make ${target}" same "${line}" "uv run --no-sync python ops/services.py ${args}"
  done <<'ROWS'
services-install|install
services-uninstall|uninstall
services-start|start market chain
services-stop|stop market chain
services-restart|restart market chain
services-status|status
ROWS
fi

finish
