#!/usr/bin/env bash
# 全套校验：静态检查 → 测试（按耗时分组并行）。本机的 `make verify` 与 CI 的各个任务跑的是同一份脚本。
#
# 用法：scripts/verify.sh [阶段…]        不给阶段时依次跑 static、py、web、ops（后三个并行）
#   static    ruff、mypy、shell 语法、tsc、eslint、密钥与本机文件检查
#   py        后端测试，不算覆盖率；跑完核对收集到的每一条都恰好跑了一次，并更新耗时缓存
#   web       主站与管理后台：构建 + vitest，不算覆盖率
#   ops       运维脚本的黑盒测试
#   coverage  前后端测试各再跑一遍并检查覆盖率门槛（80%）。比日常慢几倍，所以单独一个阶段
# 端到端不在这里，见 scripts/e2e.sh。
#
# 环境变量：
#   VERIFY_JOBS    后端测试分几组并行，默认取 CPU 核数，最多 10
#   VERIFY_GROUP   形如 2/4：后端测试只跑四组里的第 2 组（CI 用，每组占一台机器）
#
# 第一次用（没有 .venv 或 web/node_modules）时会先按锁文件装依赖；已经装过的不动。
# 日志与耗时缓存在 .verify/ 下，整个目录不进版本库，可以随时删。
# 退出码：0 全部通过；1 有失败；2 用法不对；130 / 143 被中断（已经起的测试进程会一起停掉）。兼容 bash 3.2（macOS）。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}" || exit 2
# shellcheck source=scripts/job-lib.sh
. "${ROOT}/scripts/job-lib.sh"
readonly OUT="${ROOT}/.verify"
readonly CACHE="${OUT}/durations.json"
readonly DEFAULT_STAGES="static py web ops"
readonly MAX_DEFAULT_JOBS=10
readonly OPS_LANES=4
readonly ADMIN_CONFIG="admin/vite.config.ts"
# pytest 的退出码 5：一条都没收集到。某组恰好为空时会这样，有没有漏跑由后面的核对判断。
readonly PYTEST_NO_TESTS=5

die_usage() {
  printf '%s\n用法：scripts/verify.sh [static|py|web|ops|coverage …]\n' "$1" >&2
  exit 2
}

cpu_count() {
  getconf _NPROCESSORS_ONLN 2>/dev/null || printf 4
}

default_jobs() {
  local cores
  cores="$(cpu_count)"
  if [ "${cores}" -gt "${MAX_DEFAULT_JOBS}" ]; then cores="${MAX_DEFAULT_JOBS}"; fi
  printf '%s' "${cores}"
}

is_positive() {
  [[ "$1" =~ ^[1-9][0-9]*$ ]]
}

summary_of() {
  # summary_of <日志>：工具自己打印的最后一行合计；没有则为空。去掉颜色控制符再找。
  sed $'s/\033\\[[0-9;]*m//g' "$1" | grep -aE '[0-9]+ (passed|failed)|^通过 [0-9]+，失败 [0-9]+|^共 [0-9]+ 条' | tail -n 1 | sed 's/^ *//'
}

step() {
  # step <名称> <命令…>：输出落到日志，屏幕上只留一行结果；失败时补上日志末尾，并返回 1。
  local name="$1" rc=0 started log
  shift
  log="${LOGS}/${name}.log"
  started="$(date +%s)"
  "$@" >"${log}" 2>&1 || rc=$?
  if [ "${rc}" -eq 0 ]; then
    printf '  通过  %-24s %4ds  %s\n' "${name}" "$(($(date +%s) - started))" "$(summary_of "${log}")"
    return 0
  fi
  # 一次写完：并行的几步同时失败时，各自的日志不会互相穿插。
  printf '  失败  %-24s 退出码 %d，完整日志 %s\n%s\n' "${name}" "${rc}" "${log#"${ROOT}"/}" \
    "$(tail -n 40 "${log}" | sed 's/^/        | /')"
  return 1
}

prepare() {
  # .verify 自带忽略规则：不依赖仓库的 .gitignore，删掉重来也不会弄脏工作区。
  mkdir -p "${OUT}"
  printf '*\n' >"${OUT}/.gitignore"
  LOGS="$(mktemp -d "${OUT}/run.XXXXXX")"
  # 只留最近几次的日志。
  find "${OUT}" -maxdepth 1 -type d -name 'run.*' ! -path "${LOGS}" -mmin +1440 -exec rm -rf {} +
  # uv 的默认缓存目录写不了时（受限环境）换到自己的目录，免得 `uv run` 一开始就失败。
  if ! mkdir -p "$(uv cache dir 2>/dev/null)" 2>/dev/null || ! [ -w "$(uv cache dir 2>/dev/null)" ]; then
    export UV_CACHE_DIR="${OUT}/uv-cache"
  fi
  export PYTHONDONTWRITEBYTECODE=1
}

install_missing() {
  if [ ! -x .venv/bin/pytest ]; then step install-py uv sync --locked || return 1; fi
  if [ ! -d web/node_modules/.bin ]; then step install-web pnpm -C web install --frozen-lockfile || return 1; fi
  export PATH="${ROOT}/.venv/bin:${PATH}"
}

# ---------------------------------------------------------------- 各阶段
# 每个阶段都用返回值说明成没成；后台起的每一步都要收进 pids 等完。
stage_static() {
  printf '== 静态检查\n'
  local pids=()
  step ruff ruff check . & pids+=("$!")
  step ruff-format ruff format --check . & pids+=("$!")
  step mypy mypy & pids+=("$!")
  step ops-lint make lint-ops & pids+=("$!")
  step leak-scan python scripts/leak_scan.py tree & pids+=("$!")
  { step tsc pnpm -C web typecheck && step eslint pnpm -C web lint; } & pids+=("$!")
  { step tsc-admin pnpm -C web exec tsc -b admin && step eslint-admin pnpm -C web exec eslint admin --max-warnings 0; } &
  pids+=("$!")
  wait_all "${pids[@]}"
}

run_group() {
  # run_group <pytest 参数…>：一组后端测试。
  local rc=0
  pytest -q -p no:cacheprovider "$@" || rc=$?
  if [ "${rc}" -eq "${PYTEST_NO_TESTS}" ]; then return 0; fi
  return "${rc}"
}

plan_groups() {
  # 每行一组。VERIFY_GROUP 只取其中一组，再按本机的核数细分意义不大，就在一个进程里跑。
  if [ -n "${VERIFY_GROUP:-}" ]; then
    python scripts/shard.py plan "${VERIFY_GROUP#*/}" --only "${VERIFY_GROUP%/*}"
  else
    python scripts/shard.py plan "${VERIFY_JOBS}" --cache "${CACHE}"
  fi
}

write_plan() {
  if plan_groups >"${LOGS}/plan" 2>"${LOGS}/plan.err"; then return 0; fi
  printf '  失败  分组没有做成，后端测试没有跑：%s\n' "$(cat "${LOGS}/plan.err")"
  return 1
}

run_plan() {
  # run_plan <前缀> <额外的 pytest 参数…>：把分好的每组各起一个进程，全部跑完才返回；有一组不过就返回 1。
  local prefix="$1" index=0 rc=0 group pids=()
  shift
  set -f # 参数里有方括号，不能被当成通配符展开
  while IFS= read -r group; do
    if [ -z "${group}" ]; then continue; fi
    index=$((index + 1))
    # shellcheck disable=SC2086 # 一行里是用空格隔开的多个参数，要拆开
    COVERAGE_FILE="${LOGS}/.coverage.${index}" PHASE_TIMES="${LOGS}/${prefix}-${index}.jsonl" \
      PYTHONPATH="${ROOT}/scripts" step "${prefix}-${index}" run_group -p phase_times "$@" ${group} &
    pids+=("$!")
  done <"${LOGS}/plan"
  wait_all ${pids[@]+"${pids[@]}"} || rc=1
  set +f
  return "${rc}"
}

check_nothing_lost() {
  # 收集一遍全部用例，与真正跑过的逐条核对：分组时少拼一个文件，光看「全部通过」是看不出来的。
  local targets=()
  if [ -n "${VERIFY_GROUP:-}" ]; then
    set -f
    # shellcheck disable=SC2207 # 只有一行、按空格拆开
    targets=($(cat "${LOGS}/plan"))
    set +f
  fi
  step py-collect pytest --collect-only -q -p no:cacheprovider ${targets[@]+"${targets[@]}"} || return 1
  step py-audit python scripts/shard.py audit "${LOGS}/py-collect.log" "$@"
}

stage_py() {
  printf '== 后端测试\n'
  local rc=0
  write_plan || return 1
  run_plan py || rc=1
  # 有没有漏跑与有没有失败是两回事：某组中途崩了，也要说清哪些没跑到。
  check_nothing_lost "${LOGS}"/py-*.jsonl || return 1
  grep -ahE '^SKIPPED' "${LOGS}"/py-[0-9]*.log | sed 's/^/  /' || true
  # 耗时缓存只影响下次分得匀不匀，更新不了不算失败。
  if [ -z "${VERIFY_GROUP:-}" ]; then
    python scripts/shard.py learn "${LOGS}"/py-*.jsonl --cache "${CACHE}" | sed 's/^/  /' || true
  fi
  return "${rc}"
}

stage_web() {
  printf '== 前端：构建与测试\n'
  local pids=()
  step build pnpm -C web build & pids+=("$!")
  step build-admin pnpm -C web exec vite build --config "${ADMIN_CONFIG}" & pids+=("$!")
  step vitest pnpm -C web test:quick & pids+=("$!")
  step vitest-admin pnpm -C web exec vitest run --config "${ADMIN_CONFIG}" & pids+=("$!")
  wait_all "${pids[@]}"
}

ops_lane() {
  # ops_lane <第几路>：轮流分到这一路的脚本，一个接一个跑；前面的不过，后面的照样跑。
  local index=0 rc=0 file
  for file in ops/tests/test_*.sh; do
    if [ $((index % OPS_LANES)) -eq "$1" ]; then step "$(basename "${file}" .sh)" bash "${file}" || rc=1; fi
    index=$((index + 1))
  done
  return "${rc}"
}

stage_ops() {
  # 与 make test-ops 是同一批脚本（test_p6_makefile.sh 核对那边一个不漏）；各用各的临时目录，可以并行。
  printf '== 运维脚本\n'
  local lane rc=0 pids=()
  for ((lane = 0; lane < OPS_LANES; lane++)); do
    ops_lane "${lane}" &
    pids+=("$!")
  done
  wait_all "${pids[@]}" || rc=1
  # 缺命令时脚本会跳过一部分却照样通过：说出来，免得当成都验过了。
  grep -hE '^跳过' "${LOGS}"/test_*.log | sort -u | sed 's/^/  /' || true
  return "${rc}"
}

stage_coverage() {
  printf '== 覆盖率门槛\n'
  local rc=0
  write_plan || return 1
  run_plan cov --cov --cov-report= --cov-fail-under=0 || rc=1
  step cov-audit-collect pytest --collect-only -q -p no:cacheprovider || rc=1
  step cov-audit python scripts/shard.py audit "${LOGS}/cov-audit-collect.log" "${LOGS}"/cov-*.jsonl || rc=1
  export COVERAGE_FILE="${LOGS}/.coverage"
  step cov-combine coverage combine "${LOGS}"/.coverage.* || rc=1
  # 门槛写在 pyproject.toml 的 [tool.coverage.report]，不在这里再写一份。
  step cov-python coverage report --skip-covered || rc=1
  grep '^TOTAL' "${LOGS}/cov-python.log" | sed 's/^/  /' || true
  step cov-web pnpm -C web test || rc=1
  step cov-admin pnpm -C web exec vitest run --config "${ADMIN_CONFIG}" --coverage || rc=1
  return "${rc}"
}

run_stages() {
  # run_stages <阶段…>：没有装齐依赖就一步都不跑。
  local stage rc=0 parallel=() pids=()
  prepare
  install_missing || return 1
  for stage in "$@"; do
    case "${stage}" in
      # tsc 的增量文件与构建共用：静态检查先跑完，后面才并行。
      static | coverage) "stage_${stage}" || rc=1 ;;
      *) parallel+=("${stage}") ;;
    esac
  done
  for stage in ${parallel[@]+"${parallel[@]}"}; do
    "stage_${stage}" &
    pids+=("$!")
  done
  wait_all ${pids[@]+"${pids[@]}"} || rc=1
  return "${rc}"
}

main() {
  local stages="${*:-${DEFAULT_STAGES}}" stage started rc=0
  for stage in ${stages}; do
    case "${stage}" in static | py | web | ops | coverage) ;; *) die_usage "不认得的阶段：${stage}" ;; esac
  done
  VERIFY_JOBS="${VERIFY_JOBS:-$(default_jobs)}"
  is_positive "${VERIFY_JOBS}" || die_usage "VERIFY_JOBS 要是正整数，当前为 ${VERIFY_JOBS}"
  if [ -n "${VERIFY_GROUP:-}" ] && ! [[ "${VERIFY_GROUP}" =~ ^[1-9][0-9]*/[1-9][0-9]*$ ]]; then
    die_usage "VERIFY_GROUP 要写成 2/4 这样，当前为 ${VERIFY_GROUP}"
  fi
  started="$(date +%s)"
  # shellcheck disable=SC2086 # 阶段名按空格拆开
  run_interruptible run_stages ${stages} || rc=1
  printf '用时 %d 秒\n' "$(($(date +%s) - started))"
  if [ "${rc}" -ne 0 ]; then
    printf '校验没有通过\n'
    exit 1
  fi
  printf '校验通过\n'
}

main "$@"
