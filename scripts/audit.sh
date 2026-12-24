#!/usr/bin/env bash
# 依赖漏洞检查：前端用 pnpm audit，后端把 uv.lock 导出成带哈希的清单再用 pip-audit 查。会访问 npm 与 PyPI 的公开接口。
# pip-audit 由 uvx 装在临时环境里，不进项目依赖。两边都查完才给结论。
#
# 用法：scripts/audit.sh
# 退出码：0 没有已知漏洞；1 有漏洞，或有一边没查成（网络不通也算：不能把「没查到」当成「没有」）。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}" || exit 1
readonly PIP_AUDIT="pip-audit@2.10.1"
readonly OUT="${ROOT}/.verify/audit"

mkdir -p "${OUT}" || exit 1
printf '*\n' >"${ROOT}/.verify/.gitignore"
# uv 的默认目录写不了时（受限环境）换到自己的目录。
if ! mkdir -p "$(uv cache dir)" 2>/dev/null || ! [ -w "$(uv cache dir)" ]; then export UV_CACHE_DIR="${OUT}/uv-cache"; fi
if ! mkdir -p "$(uv tool dir)" 2>/dev/null || ! [ -w "$(uv tool dir)" ]; then export UV_TOOL_DIR="${OUT}/uv-tools"; fi

audit_web() {
  pnpm -C web audit
}

audit_python() {
  # 开发依赖也查：它们在 CI 与每个人的机器上运行。
  uv export --quiet --locked --all-packages --all-groups --no-emit-workspace --format requirements-txt \
    --output-file "${OUT}/requirements.txt" >/dev/null || return 1
  printf '共 %d 个包\n' "$(grep -cE '^[A-Za-z0-9_.-]+(\[[^]]*\])?==' "${OUT}/requirements.txt")"
  uvx "${PIP_AUDIT}" --requirement "${OUT}/requirements.txt" --disable-pip --require-hashes --progress-spinner off
}

rc=0
for side in web python; do
  printf '== %s\n' "${side}"
  if ! "audit_${side}"; then
    printf '没有通过：%s（有漏洞，或没有查成，见上面的输出）\n' "${side}" >&2
    rc=1
  fi
done
exit "${rc}"
