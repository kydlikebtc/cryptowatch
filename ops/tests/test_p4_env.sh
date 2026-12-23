#!/usr/bin/env bash
# 两份环境变量模板（ops/.env.example、ops/dev.env.example）里 P4 段落的黑盒测试：
# 变量齐全、口令与联系方式不带取值、由开发模板生成的文件能被中继 / 行情 / 研究三处配置装载。
# 用法：bash ops/tests/test_p4_env.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p4-env-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly PROD="${OPS_DIR}/.env.example"
readonly DEV="${OPS_DIR}/dev.env.example"
readonly P4_PATTERN='RELAY_(ADMIN|ARCHIVE|HISTORY)_[A-Z0-9_]+|MARKET_(P4_[A-Z0-9_]+|SCORER_[A-Z]+|LSRATIO_INTERVAL_S|CALENDAR_INTERVAL_S|MACRO_SOURCES|HTTP_CONTACT)|RESEARCH_[A-Z0-9_]+'

# 生产模板里 RELAY_ADMIN_PUBLISH_PORT 是 compose 自己的变量；监听地址与路径由 compose 写死，不进模板。
readonly PROD_VARS="MARKET_CALENDAR_INTERVAL_S MARKET_HTTP_CONTACT MARKET_LSRATIO_INTERVAL_S MARKET_MACRO_SOURCES MARKET_P4_ENABLED MARKET_P4_PANEL_SETTLE_S MARKET_P4_RULES_DIR MARKET_SCORER_LIVE MARKET_SCORER_SHADOW RELAY_ADMIN_ALLOW_IPS RELAY_ADMIN_PORT RELAY_ADMIN_PUBLISH_PORT RELAY_ADMIN_SESSION_TTL_S RELAY_ADMIN_TOKEN RELAY_ARCHIVE_BLOCKS RELAY_ARCHIVE_COARSE_STEP_S RELAY_ARCHIVE_ENABLED RELAY_ARCHIVE_FULL_DAYS RELAY_ARCHIVE_MAX_BODY_BYTES RELAY_ARCHIVE_MAX_DAYS RELAY_ARCHIVE_MID_DAYS RELAY_ARCHIVE_MID_STEP_S RELAY_ARCHIVE_STEP_OVERRIDES RELAY_HISTORY_ENABLED RELAY_HISTORY_MAX_DAYS RELAY_HISTORY_RATE_PER_MIN RESEARCH_BACKFILL_RATE_SHARE RESEARCH_FROM RESEARCH_HTTP_PROXY RESEARCH_SYMBOL"
names="$(assigned_names "${PROD}" "${P4_PATTERN}")"
check "生产模板：P4 变量恰好是这一批（实际：${names:-无}）" test "${names}" = "${PROD_VARS}"
check_not "生产模板：管理口令没有生效的赋值行（空着会让中继拒绝启动）" grep -Eq '^RELAY_ADMIN_TOKEN=' "${PROD}"
check "生产模板：注释掉的口令示例是占位值" grep -Eq '^# RELAY_ADMIN_TOKEN=CHANGE_ME' "${PROD}"
check "生产模板：写了怎么生成口令" grep -q 'openssl rand -hex 32' "${PROD}"
check "生产模板：归档库备份默认关" test "$(value_of "${PROD}" BACKUP_ARCHIVE)" = "0"
for file in "${PROD}" "${DEV}"; do
  label="$(basename "${file}")"
  check "${label}：联系方式留空" test "$(value_of "${file}" MARKET_HTTP_CONTACT)" = ""
  check "${label}：影子评分留空" test "$(value_of "${file}" MARKET_SCORER_SHADOW)" = ""
  check "${label}：说明了宏观来源留空等于全部不启用" grep -Eq '留空.*(全部|都)不启用' "${file}"
done

# ---------------------------------------------------------------- 由开发模板生成的文件可用
readonly GENERATED="${WORK}/generated.env"
check "开发模板能生成本地环境变量文件" bash "${OPS_DIR}/gen-dev-env.sh" "${DEV}" "${GENERATED}"
check_not "生成的文件里没有残留的占位符" grep -Eq '^[A-Z0-9_]+=__RANDOM_HEX__' "${GENERATED}"
check "本地管理口令是现场随机的，且与其他密钥不同" bash -c '
  set -euo pipefail; set -a; . "$1"; set +a
  test "${#RELAY_ADMIN_TOKEN}" -ge 32
  test "${RELAY_ADMIN_TOKEN}" != "${RELAY_INGEST_SECRET}" && test "${RELAY_ADMIN_TOKEN}" != "${RELAY_CODE_PEPPER}"
' _ "${GENERATED}"

settings_ok() {
  # settings_ok <服务> <python 表达式>：在干净环境里导入生成的文件，再装载该服务的配置；st 是装载结果。
  env -i PATH="${PATH}" HOME="${HOME}" bash -c '
    set -euo pipefail; set -a; . "$1"; set +a
    LOG_LEVEL=CRITICAL "$2" -c "
import importlib, sys
st = importlib.import_module(sys.argv[1] + \".config\").load_settings()
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
" "$3" "$4"
  ' _ "${GENERATED}" "${P4_PYTHON}" "$1" "$2"
}

if [ -x "${P4_PYTHON}" ]; then
  check "中继配置能装载，管理后台启用且只听回环" \
    settings_ok relay "st.admin_token is not None and st.admin_host == '127.0.0.1' and st.admin_port == 8082 and st.admin_allow_ips == ()"
  check "本地没有静态产物也能起中继（页面由前端开发服务器提供）" settings_ok relay "st.admin_static_dir is None"
  check "归档库与登录库不是同一个文件" settings_ok relay "st.archive_enabled and st.archive_db_url != st.db_url"
  check "行情配置能装载，P4 默认开、没有影子评分" \
    settings_ok market "st.p4_enabled and st.scorer_live == 'scorer_v0_1' and st.scorer_shadow is None and st.http_contact is None"
  check "宏观来源默认四个，不含需要联系方式的那个" \
    settings_ok market "st.macro_sources == ('qqq', 'bitview', 'bea', 'fed')"
  check "研究配置能装载，库与产物在 data/ 下" \
    settings_ok research "st.db_url == 'sqlite:///data/research.db' and str(st.data_dir) == 'data/research'"
else
  printf '跳过：没有 %s，未做服务配置的装载检查\n' "${P4_PYTHON}"
fi

# ---------------------------------------------------------------- 产物不进版本库
check ".gitignore 忽略后台的构建产物" grep -qx 'web/dist-admin/' "${REPO_DIR}/.gitignore"
check ".gitignore 忽略根目录下的数据（研究库、交换文件）" grep -qx '/data/' "${REPO_DIR}/.gitignore"

finish
