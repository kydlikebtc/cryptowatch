#!/usr/bin/env bash
# 端到端测试：主站用例分几组并行，再跑管理后台的用例。每组自带一套本地栈（各用各的端口与临时目录），互不影响。
#
# 用法：scripts/e2e.sh [组数，默认 3]
# 环境变量：
#   E2E_PROJECT          只跑 Playwright 配置里的这一个项目，不给就跑配置里默认启用的；给了就不跑管理后台
#   E2E_BROWSER_CHANNEL  chrome = 用本机装好的 Chrome；不设则用 Playwright 自带的浏览器
#                        （先执行 pnpm -C web exec playwright install chromium）
#   E2E_BASE_PORT        起始端口，默认 18600；第 i 组用 起始 + 60×i 与它的下一个，只监听回环地址
#   E2E_SKIP_BUILD       1 = 不构建，直接用现成的 web/dist 与 web/dist-admin
# 日志与失败时的截图、trace 在 .verify/e2e/ 下。退出码：0 全部通过；1 有失败；2 用法不对；130 / 143 被中断。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/job-lib.sh
. "${ROOT}/scripts/job-lib.sh"
readonly OUT="${ROOT}/.verify/e2e"
readonly GROUPS_WANTED="${1:-3}"
readonly BASE_PORT="${E2E_BASE_PORT:-18600}"
readonly PORT_STEP=60
readonly ADMIN_OFFSET=30

for value in "${GROUPS_WANTED}" "${BASE_PORT}"; do
  if ! [[ "${value}" =~ ^[1-9][0-9]*$ ]]; then
    printf '组数与起始端口都要是正整数：%s\n用法：scripts/e2e.sh [组数]\n' "${value}" >&2
    exit 2
  fi
done

rm -rf "${OUT}"
mkdir -p "${OUT}"
printf '*\n' >"${ROOT}/.verify/.gitignore"
cd "${ROOT}/web" || exit 2
export PYTHONDONTWRITEBYTECODE=1

report() {
  # report <名称> <退出码>：一行结果；失败时补上没有通过的部分。
  local name="$1" rc="$2" log="${OUT}/$1.log" counts
  counts="$(grep -E '^ +[0-9]+ (passed|failed|flaky|skipped|did not run)' "${log}" | tr -s ' \n' ' ')"
  if [ "${rc}" -eq 0 ]; then
    printf '  通过  %-10s %s\n' "${name}" "${counts}"
    return 0
  fi
  printf '  失败  %-10s 退出码 %d %s\n%s\n' "${name}" "${rc}" "${counts}" \
    "$(grep -vE '^ +(✓|ok) ' "${log}" | tail -n 60 | sed 's/^/        | /')"
  return 1
}

run_shard() {
  local index="$1" port=$((BASE_PORT + $1 * PORT_STEP)) rc=0
  E2E_PUBLIC_PORT="${port}" E2E_INGEST_PORT="$((port + 1))" \
    pnpm exec playwright test --shard="${index}/${GROUPS_WANTED}" --reporter=list --output="${OUT}/out-${index}" \
    ${E2E_PROJECT:+"--project=${E2E_PROJECT}"} >"${OUT}/group-${index}.log" 2>&1 || rc=$?
  report "group-${index}" "${rc}"
}

run_admin() {
  local port=$((BASE_PORT + ADMIN_OFFSET)) rc=0
  E2E_ADMIN_PORT="${port}" E2E_PUBLIC_PORT="$((port + 1))" \
    pnpm exec playwright test --config admin/playwright.config.ts --output="${OUT}/out-admin" \
    >"${OUT}/admin.log" 2>&1 || rc=$?
  report admin "${rc}"
}

build() {
  # build <名称> <命令…>
  local name="$1"
  shift
  if "$@" >"${OUT}/${name}.log" 2>&1; then return 0; fi
  printf '  失败  %s\n%s\n' "${name}" "$(tail -n 40 "${OUT}/${name}.log")"
  return 1
}

run_all() {
  local index pids=()
  if [ "${E2E_SKIP_BUILD:-0}" != 1 ]; then
    build build pnpm build || return 1
    build build-admin pnpm exec vite build --config admin/vite.config.ts || return 1
  fi
  printf '== 端到端：%s 组%s\n' "${GROUPS_WANTED}" "${E2E_PROJECT:+，项目 ${E2E_PROJECT}}"
  for ((index = 1; index <= GROUPS_WANTED; index++)); do
    run_shard "${index}" &
    pids+=("$!")
  done
  if [ -z "${E2E_PROJECT:-}" ]; then
    run_admin &
    pids+=("$!")
  fi
  wait_all "${pids[@]}"
}

if ! run_interruptible run_all; then
  printf '端到端没有通过，日志在 .verify/e2e/\n'
  exit 1
fi
printf '端到端通过\n'
