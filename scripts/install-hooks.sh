#!/usr/bin/env bash
# 安装推送前检查（make hooks）：在 git 的钩子目录里放一个垫片，转到当前检出版本的 scripts/hooks/pre-push。
# 放垫片而不是拷贝脚本：规则随仓库更新，不用重装；所有工作区共用同一个钩子目录，装一次都生效。
# 已有别人的 pre-push 时不覆盖。可以重复执行。
set -euo pipefail

readonly MARK="crypto-desk pre-push shim"
HOOKS_DIR="$(git rev-parse --path-format=absolute --git-path hooks)"
readonly TARGET="${HOOKS_DIR}/pre-push"

if [ -e "${TARGET}" ] && ! grep -q "${MARK}" "${TARGET}"; then
  printf '已有别的 pre-push 钩子，没有覆盖：%s\n请在其中加一行：scripts/hooks/pre-push "$@"（标准输入要原样传过去）\n' \
    "${TARGET}" >&2
  exit 1
fi

mkdir -p "${HOOKS_DIR}"
TMP="$(mktemp "${HOOKS_DIR}/.pre-push.XXXXXX")"
trap 'rm -f "${TMP}"' EXIT
cat >"${TMP}" <<SHIM
#!/usr/bin/env bash
# ${MARK}：由 make hooks 安装，内容在仓库的 scripts/hooks/pre-push。
HOOK="\$(git rev-parse --show-toplevel)/scripts/hooks/pre-push"
if [ ! -x "\${HOOK}" ]; then
  # 检出的版本早于这项检查：没法检查就不放行，免得以为检查过了。
  printf '[pre-push] 当前检出的版本里没有 scripts/hooks/pre-push，没有检查，也没有推送\n' >&2
  printf '[pre-push] 换到较新的分支再推，或确认内容无误后用 git push --no-verify\n' >&2
  exit 1
fi
exec "\${HOOK}" "\$@"
SHIM
chmod 755 "${TMP}"
mv -f "${TMP}" "${TARGET}"
printf '已安装推送前检查：%s\n' "${TARGET}"
