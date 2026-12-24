#!/usr/bin/env bash
# Makefile 里 P6 各目标，以及 GitHub Actions 工作流的黑盒测试。假 uv 只记录参数，不连外网、不起服务、不装钩子。
# 用法：bash ops/tests/test_p6_makefile.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p6-makefile-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly CALLS="${WORK}/calls"
readonly ENV_FILE="${WORK}/test.env"
readonly DB_MARKER="sqlite:///p6-makefile-marker.db"

MAKE_BIN="${MAKE_BIN:-make}"
if ! command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  printf '跳过：没有 %s\n' "${MAKE_BIN}"
  exit 0
fi

cat >"${WORK}/fake-uv" <<'STUB'
#!/usr/bin/env bash
# 假 uv：每个参数一行写进 P6_CALLS，最后一行是导出进来的库地址；按 P6_EXIT 退出。
{
  for arg in "$@"; do printf '%s\n' "${arg}"; done
  printf 'db=%s\n' "${MARKET_DB_URL:-}"
} >>"${P6_CALLS}"
exit "${P6_EXIT:-0}"
STUB
chmod +x "${WORK}/fake-uv"
printf 'MARKET_DB_URL=%s\n' "${DB_MARKER}" >"${ENV_FILE}"

fake_exit=0
run_make() {
  # run_make <make 参数…>：不继承外层 make 的标志与本测试关心的变量；输出落到 ${WORK}/out。
  : >"${CALLS}"
  env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL -u MAKEOVERRIDES -u ARGS -u STAGES -u E2E_GROUPS -u E2E_BROWSER_CHANNEL \
    -u MARKET_DB_URL P6_CALLS="${CALLS}" P6_EXIT="${fake_exit}" \
    "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory ENV_FILE="${ENV_FILE}" UV="${WORK}/fake-uv" "$@" >"${WORK}/out" 2>&1
}
called_with() { test "$(grep -v '^db=' "${CALLS}")" = "$(printf '%s\n' "$@")"; }
out_is() { test "$(cat "${WORK}/out")" = "$1"; }
out_has() { grep -q -- "$1" "${WORK}/out"; }

# ---------------------------------------------------------------- 校验类
while IFS='|' read -r command args; do
  # shellcheck disable=SC2086 # 按空格拆成目标与参数
  run_make -n ${args} || true
  check "make ${args} 执行 ${command}" out_is "${command}"
done <<'ROWS'
scripts/verify.sh|verify
scripts/verify.sh static|verify STAGES=static
scripts/verify.sh coverage|coverage
scripts/e2e.sh 3|verify-e2e
E2E_BROWSER_CHANNEL=chrome scripts/e2e.sh 2|verify-e2e E2E_GROUPS=2 E2E_BROWSER_CHANNEL=chrome
scripts/install-hooks.sh|hooks
scripts/audit.sh|audit
ROWS
run_make -n verify "STAGES=py ops"
check "verify 可以只跑几个阶段" out_is "scripts/verify.sh py ops"
check "leak-scan 能执行" run_make leak-scan
check "leak-scan 扫的是工作区" called_with run python scripts/leak_scan.py tree
for script in verify.sh e2e.sh audit.sh install-hooks.sh hooks/pre-push; do
  check "scripts/${script} 有执行权限" test -x "${REPO_DIR}/scripts/${script}"
done

# ---------------------------------------------------------------- 压测、重算与核对
expect() {
  # expect <目标> <读不读环境变量文件：env|noenv> <python 的参数，空格隔开>
  local target="$1" env="$2" args
  read -r -a args <<<"$3"
  check "${target}：能执行" run_make "${target}"
  check "${target}：调用 python $3" called_with run python "${args[@]}"
  run_make "${target}" ARGS="--days 7 --out x.json"
  check "${target}：ARGS 原样转过去" called_with run python "${args[@]}" --days 7 --out x.json
  if [ "${env}" = env ]; then
    check "${target}：环境变量文件里的变量导出给了命令" grep -qx "db=${DB_MARKER}" "${CALLS}"
  else
    check "${target}：不带本机的库地址" grep -qx 'db=' "${CALLS}"
  fi
  fake_exit=1
  check_not "${target}：命令失败时 make 也失败" run_make "${target}"
  fake_exit=0
}
expect relay-loadtest noenv "-m relay.loadtest"
expect market-soak noenv "-m market.runtime.soak"
expect market-coinbase-backfill env "-m market.runtime.coinbase_backfill"
expect market-raw-replay env "-m market.raw_replay"
expect structure-compare env "-m market.runtime.structure_compare"
expect macro-release-probe noenv "-m market.p4.macro.probe"
expect chain-sentinel-replay env "-m chain sentinel-replay"
expect squeeze-rescore env "-m squeeze.rescore"
expect squeeze-benchfill env "-m squeeze.benchfill"

# ---------------------------------------------------------------- 帮助与聚合目标
readonly TARGETS="verify coverage verify-e2e hooks leak-scan audit relay-loadtest market-soak market-coinbase-backfill
  structure-compare macro-release-probe chain-sentinel-replay squeeze-rescore squeeze-benchfill market-raw-replay
  research-evidence research-scorer-diff"
check "make help 能执行" run_make help
for target in ${TARGETS}; do check "help 列出 ${target}" out_has "^  ${target}  *[^ ]"; done
check "能打印 make 的规则库" run_make -pn help
for target in ${TARGETS}; do
  check "${target} 登记为伪目标" sh -c "grep '^\.PHONY:' '${WORK}/out' | tr ' ' '\n' | grep -qx -- '${target}'"
done
# 新加的测试脚本忘了登记，就等于没有这条测试；整个目录逐个核对。
run_make -n test-ops
for file in "${OPS_DIR}"/tests/test_*.sh; do
  check "test-ops 带上 $(basename "${file}")" out_has "bash ops/tests/$(basename "${file}")"
done
run_make -n lint-ops
for file in "${OPS_DIR}"/tests/*.sh "${REPO_DIR}"/scripts/*.sh "${REPO_DIR}"/scripts/hooks/*; do
  check "lint-ops 检查 ${file#"${REPO_DIR}"/}" out_has "bash -n ${file#"${REPO_DIR}"/}"
done
run_make -n test-py
check "日常的后端测试不算覆盖率" out_is "${WORK}/fake-uv run pytest"

# ---------------------------------------------------------------- GitHub Actions
readonly FLOWS="${REPO_DIR}/.github/workflows"
for file in ci.yml weekly.yml; do
  flow="${FLOWS}/${file}"
  check "${file}：存在" test -s "${flow}"
  check "${file}：默认只有读权限" grep -Eq '^permissions:$' "${flow}"
  check_not "${file}：没有任何写权限" grep -Eq '^ *[a-z-]+: *write' "${flow}"
  check_not "${file}：不用 pull_request_target（它会把写权限交给外来代码）" grep -q pull_request_target "${flow}"
  check_not "${file}：不引用任何密钥" grep -q 'secrets\.' "${flow}"
  check_not "${file}：引用的 action 全部固定到提交哈希，并注明版本" \
    sh -c "grep -E '^ *(- )?uses:' '${flow}' | grep -vE 'uses: [A-Za-z0-9_./-]+@[0-9a-f]{40} # v[0-9.]+\$'"
  check "${file}：每个任务都有时限" test \
    "$(grep -c '^    timeout-minutes:' "${flow}")" -eq "$(grep -c '^    runs-on:' "${flow}")"
  check "${file}：检出代码时都不留令牌" test \
    "$(grep -c 'persist-credentials: false' "${flow}")" -eq "$(grep -c 'uses: actions/checkout@' "${flow}")"
done
check "CI 跑的就是本机那几份脚本" sh -c "
  for stage in static py web ops coverage; do grep -q \"scripts/verify.sh \${stage}\" '${FLOWS}/ci.yml' || exit 1; done
  grep -q 'scripts/e2e.sh' '${FLOWS}/ci.yml' && grep -q 'leak_scan.py history' '${FLOWS}/ci.yml'"
check "main 上按提交分组：连着推几次，中间那次不会被取消" \
  grep -Fq "group: ci-\${{ github.ref == 'refs/heads/main' && github.sha || github.ref }}" "${FLOWS}/ci.yml"
check "每周任务带多浏览器与依赖漏洞" sh -c "
  grep -q 'scripts/audit.sh' '${FLOWS}/weekly.yml' && grep -q 'E2E_PROJECT' '${FLOWS}/weekly.yml' &&
  grep -q 'schedule:' '${FLOWS}/weekly.yml' && grep -q 'workflow_dispatch:' '${FLOWS}/weekly.yml'"

finish
