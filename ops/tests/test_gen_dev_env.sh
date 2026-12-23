#!/usr/bin/env bash
# ops/gen-dev-env.sh 的黑盒测试。用法：bash ops/tests/test_gen_dev_env.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GEN="${SCRIPT_DIR}/../gen-dev-env.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/gen-env-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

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

cat >"${WORK}/tpl" <<'TPL'
# 注释 __RANDOM_HEX__ 不应被替换
A=__RANDOM_HEX__
B=__RANDOM_HEX__
C=plain
TPL

OUT="${WORK}/out.env"
check "生成成功" bash "${GEN}" "${WORK}/tpl" "${OUT}"
check "输出里的赋值行不再含占位符" sh -c "! grep -v '^#' '${OUT}' | grep -q '__RANDOM_HEX__'"
check "注释行原样保留" grep -q '^# 注释 __RANDOM_HEX__ 不应被替换$' "${OUT}"
check "普通行原样保留" grep -q '^C=plain$' "${OUT}"
check "密钥是 64 位十六进制" grep -Eq '^A=[0-9a-f]{64}$' "${OUT}"
A_VAL="$(grep '^A=' "${OUT}" | cut -d= -f2)"
B_VAL="$(grep '^B=' "${OUT}" | cut -d= -f2)"
check "两个密钥互不相同" test "${A_VAL}" != "${B_VAL}"
MODE="$(ls -l "${OUT}" | cut -c1-10)"
check "文件权限仅属主可读写" test "${MODE}" = "-rw-------"

# 已存在时不覆盖（否则会让已生成的订阅码全部失效）。
cp "${OUT}" "${WORK}/before"
check_not "目标已存在时拒绝覆盖并返回非 0" bash "${GEN}" "${WORK}/tpl" "${OUT}"
check "拒绝覆盖后内容不变" cmp -s "${OUT}" "${WORK}/before"

check_not "模板不存在时返回非 0" bash "${GEN}" "${WORK}/nope" "${WORK}/x.env"
check_not "模板不存在时不产生输出文件" test -e "${WORK}/x.env"
check_not "缺少参数时返回非 0" bash "${GEN}"

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
