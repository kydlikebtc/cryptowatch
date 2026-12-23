#!/usr/bin/env bash
# Makefile 里 P4 各目标的黑盒测试：假 uv / 假 pnpm 只记录参数，不连外网、不起服务、不读仓库根的 .env.dev；
# 再用真实的命令行解析器核对「传过去的参数对方认得」（只解析，不执行）。
# 用法：bash ops/tests/test_p4_makefile.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p4-makefile-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly CALLS="${WORK}/calls"
readonly ENV_FILE="${WORK}/test.env"
readonly DB_MARKER="sqlite:///p4-makefile-marker.db"

MAKE_BIN="${MAKE_BIN:-make}"
if ! command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  printf '跳过：没有 %s\n' "${MAKE_BIN}"
  exit 0
fi

for tool in uv pnpm; do
  cat >"${WORK}/fake-${tool}" <<STUB
#!/usr/bin/env bash
# 假 ${tool}：每个参数一行追加到 P4_CALLS，调用之间用 -- 隔开，按 P4_EXIT 退出。
{
  for arg in "\$@"; do printf '%s\n' "\${arg}"; done
  printf '%s\n' "db=\${RESEARCH_DB_URL:-}" "--"
} >>"\${P4_CALLS}"
exit "\${P4_EXIT:-0}"
STUB
  chmod +x "${WORK}/fake-${tool}"
done
printf 'RESEARCH_DB_URL=%s\n' "${DB_MARKER}" >"${ENV_FILE}"

fake_exit=0
run_make() {
  # run_make <make 参数…>：不继承外层 make 的标志与本测试关心的变量；输出落到 ${WORK}/out。
  : >"${CALLS}"
  env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL -u MAKEOVERRIDES -u ARGS -u E2E_BROWSER_CHANNEL -u RESEARCH_DB_URL \
    -u P4_SOURCE -u P4_FROM -u P4_TO -u P4_PANEL -u P4_VERSION -u P4_STUDY -u P4_WINDOWS -u P4_EVENTS \
    -u P4_SPLIT_BY -u P4_BARS -u P4_OUT -u P4_FILE \
    P4_CALLS="${CALLS}" P4_EXIT="${fake_exit}" "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory \
    ENV_FILE="${ENV_FILE}" UV="${WORK}/fake-uv" PNPM="${WORK}/fake-pnpm" "$@" >"${WORK}/out" 2>&1
}

called_with() {
  # called_with <参数…>：恰好调用了一次，参数逐个相同（环境变量文件里的变量另外核对）。
  test "$(grep -c '^--$' "${CALLS}")" -eq 1 || return 1
  test "$(grep -v -e '^--$' -e '^db=' "${CALLS}")" = "$(printf '%s\n' "$@")"
}
never_called() { test ! -s "${CALLS}"; }
out_has() { grep -q -- "$1" "${WORK}/out"; }

readonly RESEARCH_CLI='from research.cli import build_parser'
readonly MARKET_CLI='from market.p4.cli import build_parser'
cli_accepts() {
  # cli_accepts <导入语句> <参数…>：真实的命令行解析器认得这些参数。
  "${P4_PYTHON}" -c "import sys
$1
build_parser().parse_args(sys.argv[1:])" "${@:2}"
}

have_python=1
if [ ! -x "${P4_PYTHON}" ]; then
  have_python=0
  printf '跳过：没有 %s，未核对命令行参数\n' "${P4_PYTHON}"
fi

expect() {
  # expect <research|market.p4> <期望的参数，用 | 分隔> <make 参数…>：
  # 能执行、恰好调用 python -m <模块> 一次、导出了环境变量文件，且真实的命令行认得这些参数。
  local module="$1" cli args desc="$3"
  IFS='|' read -r -a args <<<"$2"
  shift 2
  if [ "$#" -gt 1 ]; then desc="$*"; fi
  check "${desc}：能执行" run_make "$@"
  check "${desc}：调用 python -m ${module} ${args[*]}" called_with run python -m "${module}" "${args[@]}"
  check "${desc}：环境变量文件里的变量导出给了命令" grep -qx "db=${DB_MARKER}" "${CALLS}"
  if [ "${have_python}" -eq 1 ]; then
    cli="${RESEARCH_CLI}"
    if [ "${module}" = "market.p4" ]; then cli="${MARKET_CLI}"; fi
    check "${desc}：命令行认得这些参数" cli_accepts "${cli}" "${args[@]}"
  fi
}

refuse() {
  # refuse <用法里应有的字样> <make 参数…>：缺参数时失败、不执行任何命令、给出用法。
  local usage="$1"
  shift
  check_not "$*：缺参数时失败" run_make "$@"
  check "$*：缺参数时不执行任何命令" never_called
  check "$*：缺参数时给出用法" out_has "${usage}"
}

# ---------------------------------------------------------------- 研究侧
expect research "backfill|--source|all" research-backfill
expect research "backfill|--source|deribit_dvol|--from|2021-01-01|--to|2022-01-01" \
  research-backfill P4_SOURCE=deribit_dvol P4_FROM=2021-01-01 P4_TO=2022-01-01
expect research "status" research-status
expect research "panel|build|--to|2026-12-01" research-panel P4_TO=2026-12-01
expect research "panel|build|--from|2022-01-01|--to|2026-12-01|--panel|a1" \
  research-panel P4_FROM=2022-01-01 P4_TO=2026-12-01 P4_PANEL=a1
refuse "make research-panel P4_TO=" research-panel P4_PANEL=a1
expect research "study|factors|--panel|a1" research-study P4_PANEL=a1
expect research "study|factors|--panel|a1|--windows|24,72" research-study P4_PANEL=a1 P4_WINDOWS=24,72
expect research "study|events|--panel|a1" research-study P4_STUDY=events P4_PANEL=a1
expect research "study|events|--events|e.jsonl|--windows|1,4|--split-by|V_dvol_pct90|--panel|a1" \
  research-study P4_STUDY=events P4_EVENTS=e.jsonl P4_WINDOWS=1,4 P4_SPLIT_BY=V_dvol_pct90 P4_PANEL=a1
refuse "make research-study P4_PANEL=.*P4_STUDY=events" research-study
# 不给面板时，事件研究的留出集边界与因子研究不同，会用到还封着的那一段。
refuse "make research-study P4_PANEL=" research-study P4_STUDY=events
refuse "factors 或 events" research-study P4_PANEL=a1 P4_STUDY=typo
expect research "fit|scorer|--panel|a1|--version|scorer_v1_0" research-fit P4_PANEL=a1 P4_VERSION=scorer_v1_0
refuse "make research-fit P4_PANEL=.*P4_VERSION=" research-fit P4_PANEL=a1
expect research "import|p2|data/exchange/p2" research ARGS="import p2 data/exchange/p2"
refuse "make research ARGS=" research

# ---------------------------------------------------------------- 行情侧
OUT_DIR="${WORK}/out dir/p2"
expect market.p4 "long-replay|--bars|bars dir|--out|${OUT_DIR}" long-replay "P4_BARS=bars dir" "P4_OUT=${OUT_DIR}"
refuse "make long-replay P4_BARS=.*P4_OUT=" long-replay P4_BARS=x
expect market.p4 "export-panel|--from|2026-12-01|--to|2026-12-08|--out|panel.jsonl" \
  p4-export P4_FROM=2026-12-01 P4_TO=2026-12-08 P4_OUT=panel.jsonl
refuse "make p4-export P4_FROM=" p4-export P4_TO=2026-12-08 P4_OUT=panel.jsonl
expect market.p4 "import-baseline|--file|seed dir/baseline.jsonl" p4-import-baseline "P4_FILE=seed dir/baseline.jsonl"
refuse "make p4-import-baseline P4_FILE=" p4-import-baseline
expect market.p4 "replay-diff|--bars|b|--out|diff.jsonl" market-p4 ARGS="replay-diff --bars b --out diff.jsonl"
refuse "make market-p4 ARGS=" market-p4

if [ "${have_python}" -eq 1 ]; then
  check_not "参数核对本身有效：不存在的子命令会被拒绝" cli_accepts "${RESEARCH_CLI}" no-such-command
fi

# 留出集只能手敲完整命令打开：Makefile 不给捷径。
check_not "没有任何目标会打开留出集" grep -q -- '--unseal-holdout' "${REPO_DIR}/Makefile"

# ---------------------------------------------------------------- 灌样例与管理后台
check "seed-p4：能执行" run_make seed-p4
check "seed-p4：调用灌样例的脚本" called_with run python ops/seed-p4.py --fixtures tests/fixtures/contract
check "seed 的空跑能展开" run_make -n seed
check_not "聚合目标 seed 不含 P4（seed-p4 单独执行）" out_has "seed-p4"
check "dev-admin：能执行" run_make dev-admin
check "dev-admin：用后台自己的构建配置起开发服务器" \
  called_with -C web exec vite --config admin/vite.config.ts
check_not "dev-admin：不把环境变量文件里的密钥带给前端进程" grep -qx "db=${DB_MARKER}" "${CALLS}"
check "build-admin：能执行" run_make build-admin
check "build-admin：构建后台" called_with -C web exec vite build --config admin/vite.config.ts
check "e2e-admin 的空跑能展开" run_make -n e2e-admin E2E_BROWSER_CHANNEL=chrome
check "e2e-admin：先构建再跑，浏览器可指定" sh -c "
  grep -q 'vite build --config admin/vite.config.ts' '${WORK}/out' &&
  grep -q 'E2E_BROWSER_CHANNEL=chrome .*playwright test --config admin/playwright.config.ts' '${WORK}/out'"

fake_exit=1
for target in research-status seed-p4 build-admin; do
  check_not "${target}：命令失败时 make 也失败" run_make "${target}"
done
fake_exit=0

# ---------------------------------------------------------------- 帮助与聚合目标
readonly TARGETS="research market-p4 research-backfill research-status research-panel research-study research-fit
  long-replay p4-export p4-import-baseline seed-p4 dev-admin build-admin test-admin lint-admin e2e-admin"
check "make help 能执行" run_make help
for target in ${TARGETS}; do check "help 列出 ${target}" out_has "^  ${target}  *[^ ]"; done
check "能打印 make 的规则库" run_make -pn help
for target in ${TARGETS}; do
  check "${target} 登记为伪目标" sh -c "grep '^\.PHONY:' '${WORK}/out' | tr ' ' '\n' | grep -qx -- '${target}'"
done
check "test 的空跑能展开" run_make -n test
check "test 带上管理后台的用例" out_has "vitest run --config admin/vite.config.ts --coverage"
for script in test_p4_backup test_p4_compose test_p4_env test_p4_makefile test_seed_p4; do
  check "test 带上 ${script}.sh" out_has "bash ops/tests/${script}.sh"
done
check "lint 的空跑能展开" run_make -n lint
check "lint 带上管理后台的类型检查" out_has "tsc -b admin"
for script in p4_lib test_p4_backup test_p4_compose test_p4_env test_p4_makefile test_seed_p4; do
  check "lint 对 ${script}.sh 做语法检查" out_has "bash -n ops/tests/${script}.sh"
done
for tool in "ruff check" "ruff format --check" "mypy --strict"; do
  check "lint 对 seed-p4.py 跑 ${tool}" out_has "${tool} ops/seed-p4.py"
done

finish
