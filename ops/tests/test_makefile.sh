#!/usr/bin/env bash
# Makefile 里 P2 两个目标（history-replay、notify-test）的黑盒测试。
# 用一个只记录参数的假 uv 顶替真的（make 变量 UV），所以不会启动行情服务、不访问外网、不发任何消息；
# 环境变量文件也是临时生成的，不读仓库根的 .env.dev。需要 make（想换一个 make 来跑就设 MAKE_BIN，例如 MAKE_BIN=gmake）。
# 用法：bash ops/tests/test_makefile.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/makefile-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

MAKE_BIN="${MAKE_BIN:-make}"
if ! command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  printf '跳过：没有 %s\n' "${MAKE_BIN}"
  exit 0
fi

passed=0
failed=0
check() {
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    passed=$((passed + 1))
    printf 'ok   - %s\n' "${desc}"
  else
    failed=$((failed + 1))
    printf 'FAIL - %s\n' "${desc}"
  fi
}
check_not() {
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    failed=$((failed + 1))
    printf 'FAIL - %s\n' "${desc}"
  else
    passed=$((passed + 1))
    printf 'ok   - %s\n' "${desc}"
  fi
}

# ---------------------------------------------------------------- 夹具：假 uv 与临时环境变量文件
readonly UV_LOG="${WORK}/uv.log"
readonly ENV_FILE="${WORK}/test.env"
readonly DB_MARKER="sqlite:///makefile-test-marker.db"

cat >"${WORK}/fake-uv" <<'STUB'
#!/usr/bin/env bash
# 假 uv：把收到的参数（每行一个）与关心的环境变量写到 FAKE_UV_LOG，然后按 FAKE_UV_EXIT 退出。
{
  printf 'argc=%d\n' "$#"
  for arg in "$@"; do printf 'arg=%s\n' "${arg}"; done
  printf 'env.MARKET_DB_URL=%s\n' "${MARKET_DB_URL:-}"
  printf 'env.NOTIFY_MIN_SEVERITY=%s\n' "${NOTIFY_MIN_SEVERITY:-}"
} >"${FAKE_UV_LOG}"
exit "${FAKE_UV_EXIT:-0}"
STUB
chmod +x "${WORK}/fake-uv"

# 全是测试用的假值；NOTIFY_MIN_SEVERITY 用来确认文件里的变量确实导出给了被调用的命令。
cat >"${ENV_FILE}" <<ENV
MARKET_DB_URL=${DB_MARKER}
RELAY_INGEST_SECRET=test-only-not-a-secret
NOTIFY_MIN_SEVERITY=alert
ENV

uv_exit=0
run_make() {
  # run_make <make 参数…>：在仓库根执行；不继承外层 make 的标志与本测试关心的变量。
  # 输出落到 ${WORK}/out，退出码原样返回；每次调用前清掉假 uv 的记录。
  rm -f "${UV_LOG}"
  env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL -u MAKEOVERRIDES \
    -u HISTORY_FROM -u HISTORY_TO -u HISTORY_OUT -u CHANNEL \
    FAKE_UV_LOG="${UV_LOG}" FAKE_UV_EXIT="${uv_exit}" \
    "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory ENV_FILE="${ENV_FILE}" UV="${WORK}/fake-uv" "$@" \
    >"${WORK}/out" 2>&1
}

args_are() {
  # args_are <期望参数…>：假 uv 收到的参数个数与内容都和期望逐个相同。
  test "$(grep -c '^arg=' "${UV_LOG}")" -eq "$#" || return 1
  test "$(grep '^arg=' "${UV_LOG}")" = "$(printf 'arg=%s\n' "$@")"
}

uv_called() { test -f "${UV_LOG}"; }
out_has() { grep -q -- "$1" "${WORK}/out"; }

# ---------------------------------------------------------------- history-replay
check "history-replay：给了起止日期时成功" \
  run_make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01
check "history-replay：调用 python -m market history-replay --from … --to …" \
  args_are run python -m market history-replay --from 2026-11-01 --to 2026-12-01
check "history-replay：环境变量文件里的变量导出给了命令" grep -qx "env.MARKET_DB_URL=${DB_MARKER}" "${UV_LOG}"

OUT_PATH="${WORK}/out dir/replay.jsonl"
check "history-replay：带输出路径时成功" \
  run_make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01 "HISTORY_OUT=${OUT_PATH}"
check "history-replay：输出路径作为 --out 的单个参数传入（含空格也不拆开）" \
  args_are run python -m market history-replay --from 2026-11-01 --to 2026-12-01 --out "${OUT_PATH}"

check_not "history-replay：缺结束日期时失败" run_make history-replay HISTORY_FROM=2026-11-01
check_not "history-replay：缺结束日期时不执行任何命令" uv_called
check "history-replay：缺参数时给出用法" out_has "HISTORY_FROM=YYYY-MM-DD HISTORY_TO=YYYY-MM-DD"
check_not "history-replay：缺开始日期时失败" run_make history-replay HISTORY_TO=2026-12-01
check_not "history-replay：缺开始日期时不执行任何命令" uv_called
check_not "history-replay：两个日期都没给时失败" run_make history-replay
check_not "history-replay：两个日期都没给时不执行任何命令" uv_called

uv_exit=1
check_not "history-replay：命令失败时 make 也失败" \
  run_make history-replay HISTORY_FROM=2026-11-01 HISTORY_TO=2026-12-01
uv_exit=0

# ---------------------------------------------------------------- notify-test
check "notify-test：给了渠道名时成功" run_make notify-test CHANNEL=feishu
check "notify-test：调用 python -m market notify-test --channel …" \
  args_are run python -m market notify-test --channel feishu
check "notify-test：环境变量文件里的推送变量导出给了命令" grep -qx "env.NOTIFY_MIN_SEVERITY=alert" "${UV_LOG}"

check_not "notify-test：没给渠道名时失败" run_make notify-test
check_not "notify-test：没给渠道名时不执行任何命令（不会误发消息）" uv_called
check "notify-test：缺参数时给出用法" out_has "make notify-test CHANNEL="
check "notify-test：用法里列出三个渠道名" sh -c "grep -q telegram '${WORK}/out' && grep -q feishu '${WORK}/out' && grep -q wecom '${WORK}/out'"

uv_exit=1
check_not "notify-test：发送失败（命令非 0）时 make 也失败" run_make notify-test CHANNEL=telegram
check "notify-test：失败那次确实调用过命令" uv_called
uv_exit=0

# ---------------------------------------------------------------- 帮助与测试入口
check "make help 能执行" run_make help
check "help 列出 history-replay" out_has "history-replay  *[^ ]"
check "help 列出 notify-test" out_has "notify-test  *[^ ]"

check "test-ops 的空跑能展开" run_make -n test-ops
for script in test_backup.sh test_gen_dev_env.sh test_market_healthcheck.sh test_compose.sh \
  test_env_templates.sh test_makefile.sh; do
  check "test-ops 包含 ${script}" out_has "bash ops/tests/${script}"
done
check "lint-ops 的空跑能展开" run_make -n lint-ops
for script in test_env_templates.sh test_makefile.sh; do
  check "lint-ops 对 ${script} 做语法检查" out_has "bash -n ops/tests/${script}"
done

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
