# shellcheck shell=bash
# P4 各断言脚本（test_p4_*.sh、test_seed_p4.sh）共用的小函数；由它们 source，不单独执行。
# 引用方要先 set -euo pipefail，结尾调用 finish。

P4_PASSED=0
P4_FAILED=0
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck disable=SC2034 # 引用方用
OPS_DIR="${REPO_DIR}/ops"
# 需要装载各服务配置的检查用它；没有虚拟环境时由引用方跳过那几项。
P4_PYTHON="${P4_PYTHON:-${REPO_DIR}/.venv/bin/python}"

ok() {
  P4_PASSED=$((P4_PASSED + 1))
  printf 'ok   - %s\n' "$1"
}

fail() {
  P4_FAILED=$((P4_FAILED + 1))
  printf 'FAIL - %s\n' "$1"
}

check() {
  # check <描述> <命令...>：命令成功记通过，否则记失败。
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then ok "${desc}"; else fail "${desc}"; fi
}

check_not() {
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then fail "${desc}"; else ok "${desc}"; fi
}

same() {
  # same <实际> <期望>：两边都非空且完全相同。
  test -n "$1" && test "$1" = "$2"
}

assigned_names() {
  # assigned_names <文件> <变量名正则>：文件里出现过的赋值（含注释掉的示例行），排序去重后空格相连。
  grep -oE "^#? ?($2)=" "$1" | tr -d '# =' | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//' || true
}

value_of() {
  # value_of <文件> <变量名>：未被注释的赋值行的取值；没有这样的行则失败。
  grep -E "^$2=" "$1" | head -n 1 | cut -d= -f2-
}

finish() {
  printf '\n通过 %d，失败 %d\n' "${P4_PASSED}" "${P4_FAILED}"
  test "${P4_FAILED}" -eq 0
}
