#!/usr/bin/env bash
# 环境变量模板（ops/.env.example、ops/dev.env.example）里 P2 推送变量的黑盒测试：
# 六个 NOTIFY_* 都在、密钥类全部留空、带有「不要把令牌提交进仓库」的提醒、没有形似真实令牌的内容，
# 并且由开发模板生成的文件能被 bash 导入、能被 market 的配置装载（需要仓库根的 .venv，没有则跳过）。
# 只需要 bash 与 grep。用法：bash ops/tests/test_env_templates.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPS_DIR="${SCRIPT_DIR}/.."
REPO_DIR="${OPS_DIR}/.."
MARKET_PYTHON="${MARKET_PYTHON:-${REPO_DIR}/.venv/bin/python}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/env-templates-test.XXXXXX")"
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

# 规格第 8 节的六个变量；前五个是密钥或与密钥成对，模板里必须留空。
readonly SECRET_VARS="NOTIFY_FEISHU_SECRET NOTIFY_FEISHU_WEBHOOK NOTIFY_TELEGRAM_BOT_TOKEN NOTIFY_TELEGRAM_CHAT_ID NOTIFY_WECOM_WEBHOOK"
readonly ALL_VARS="NOTIFY_FEISHU_SECRET NOTIFY_FEISHU_WEBHOOK NOTIFY_MIN_SEVERITY NOTIFY_TELEGRAM_BOT_TOKEN NOTIFY_TELEGRAM_CHAT_ID NOTIFY_WECOM_WEBHOOK"
readonly WARNING="不要把令牌提交进仓库"

notify_names() {
  # notify_names <文件>：文件里出现过的 NOTIFY_* 赋值（含被注释掉的），排序去重后以空格相连。
  grep -oE '^#? ?NOTIFY_[A-Z0-9_]+=' "$1" | tr -d '# =' | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//' || true
}

value_of() {
  # value_of <文件> <变量名>：未被注释的赋值行的取值；没有这样的行则失败。
  grep -E "^$2=" "$1" | head -n 1 | cut -d= -f2-
}

looks_real() {
  # looks_real <文件>：文件里有形似真实令牌 / webhook 的内容则成功（这是坏事）。
  # Telegram 令牌：一串数字 + 冒号 + 三十多位字符；飞书 / 企业微信：官方域名后跟一长串十六进制标识。
  grep -Eq '[0-9]{8,}:[A-Za-z0-9_-]{30,}' "$1" ||
    grep -Eq 'open\.(feishu|larksuite)\.(cn|com)/open-apis/bot/v2/hook/[0-9A-Za-z-]{16,}' "$1" ||
    grep -Eq 'qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[0-9A-Za-z-]{16,}' "$1"
}

check_template() {
  # check_template <文件> <称呼>
  local file="$1" label="$2" name
  check "${label}：存在" test -f "${file}"
  check "${label}：恰好列出规格第 8 节的六个 NOTIFY_* 变量" test "$(notify_names "${file}")" = "${ALL_VARS}"
  for name in ${SECRET_VARS}; do
    check "${label}：${name} 留空（不带任何取值）" test "$(value_of "${file}" "${name}")" = ""
    check "${label}：${name} 是未被注释的赋值行" grep -Eq "^${name}=\$" "${file}"
  done
  check "${label}：NOTIFY_MIN_SEVERITY 的默认值是 warn" test "$(value_of "${file}" NOTIFY_MIN_SEVERITY)" = "warn"
  check "${label}：写明「${WARNING}」" grep -q "${WARNING}" "${file}"
  check "${label}：说明了三档严重度" grep -Eq 'info.*warn.*alert' "${file}"
  check_not "${label}：没有形似真实令牌或 webhook 的内容" looks_real "${file}"
}

check_template "${OPS_DIR}/.env.example" "生产模板"
check_template "${OPS_DIR}/dev.env.example" "开发模板"

# ---------------------------------------------------------------- 其余由本期改动的文件也不许带令牌
for file in "${OPS_DIR}/compose.yml" "${REPO_DIR}/Makefile" "${REPO_DIR}/README.md"; do
  check_not "$(basename "${file}")：没有形似真实令牌或 webhook 的内容" looks_real "${file}"
done

# looks_real 自身要能认出真东西的形状（否则上面的检查形同虚设）。样本是拼出来的假值。
printf '%s:%s\n' "1234567890" "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" >"${WORK}/fake-token"
printf 'https://open.feishu.cn/open-apis/bot/v2/hook/%s\n' "00000000-0000-0000-0000-000000000000" >"${WORK}/fake-feishu"
printf 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=%s\n' "00000000-0000-0000-0000-000000000000" >"${WORK}/fake-wecom"
check "检查器认得出 Telegram 令牌的形状" looks_real "${WORK}/fake-token"
check "检查器认得出飞书 webhook 的形状" looks_real "${WORK}/fake-feishu"
check "检查器认得出企业微信 webhook 的形状" looks_real "${WORK}/fake-wecom"

# ---------------------------------------------------------------- 存放令牌的文件不进版本库
GITIGNORE="${REPO_DIR}/.gitignore"
check ".gitignore 忽略 .env（生产用的 ops/.env）" grep -qx '\.env' "${GITIGNORE}"
check ".gitignore 忽略 .env.*（本地用的 .env.dev）" grep -qx '\.env\.\*' "${GITIGNORE}"
check ".gitignore 仍然放行模板 .env.example" grep -qx '!\.env\.example' "${GITIGNORE}"

# ---------------------------------------------------------------- 由开发模板生成的文件可用
GENERATED="${WORK}/generated.env"
check "开发模板能生成本地环境变量文件" bash "${OPS_DIR}/gen-dev-env.sh" "${OPS_DIR}/dev.env.example" "${GENERATED}"
check "生成的文件能被 bash 以 set -a 导入" bash -c 'set -euo pipefail; set -a; . "$1"; set +a' _ "${GENERATED}"
check "导入后五个渠道变量都是空串" bash -c '
  set -euo pipefail; set -a; . "$1"; set +a
  test -z "${NOTIFY_TELEGRAM_BOT_TOKEN}${NOTIFY_TELEGRAM_CHAT_ID}${NOTIFY_FEISHU_WEBHOOK}${NOTIFY_FEISHU_SECRET}${NOTIFY_WECOM_WEBHOOK}"
' _ "${GENERATED}"

settings_ok() {
  # settings_ok <python 表达式>：导入生成的文件后装载 market.config.Settings，st 是装载结果。
  # 先清掉继承来的同类变量，保证结果只取决于模板。
  env -u NOTIFY_TELEGRAM_BOT_TOKEN -u NOTIFY_TELEGRAM_CHAT_ID -u NOTIFY_FEISHU_WEBHOOK \
    -u NOTIFY_FEISHU_SECRET -u NOTIFY_WECOM_WEBHOOK -u NOTIFY_MIN_SEVERITY \
    bash -c '
      set -euo pipefail; set -a; . "$1"; set +a
      LOG_LEVEL=CRITICAL "$2" -c "
import sys
from market.config import Settings
st = Settings()
sys.exit(0 if eval(sys.argv[1]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
" "$3"
    ' _ "${GENERATED}" "${MARKET_PYTHON}" "$1"
}

if [ -x "${MARKET_PYTHON}" ]; then
  check "生成的文件能被 market 配置装载" settings_ok "True"
  check "默认不启用任何推送渠道" settings_ok "st.notify_channels() == ()"
  check "默认最低严重度为 warn" settings_ok "st.notify_min_severity == 'warn'"
else
  printf '跳过：没有 %s，未做服务配置的装载检查\n' "${MARKET_PYTHON}"
fi

# ---------------------------------------------------------------- P3：链上服务的变量
readonly CHAIN_DEV_VARS="CHAIN_CEX_INTERVAL_S CHAIN_CEX_VENUES CHAIN_CONTEXT_MAX_AGE_S CHAIN_DB_URL CHAIN_HL_ENABLED CHAIN_HTTP_PROXY CHAIN_INTERVAL_S CHAIN_LIQ_CALIBRATE_INTERVAL_S CHAIN_MARKET_DB_URL CHAIN_RETENTION_DAYS CHAIN_RULES_DIR CHAIN_STATUS_PATH CHAIN_SYMBOL CHAIN_WATCHDOG_STALL_S"
chain_names="$(grep -oE '^#? ?CHAIN_[A-Z0-9_]+=' "${OPS_DIR}/dev.env.example" | tr -d '# =' | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//' || true)"
check "开发模板：列出本地会用到的 CHAIN_* 变量（实际：${chain_names:-无}）" test "${chain_names}" = "${CHAIN_DEV_VARS}"
check "开发模板：只读市场库指向行情服务写的那个库" \
  test "$(value_of "${OPS_DIR}/dev.env.example" CHAIN_MARKET_DB_URL)" = "$(value_of "${OPS_DIR}/dev.env.example" MARKET_DB_URL)"
check "开发模板：链上服务用自己的库" \
  test "$(value_of "${OPS_DIR}/dev.env.example" CHAIN_DB_URL)" = "sqlite:///data/chain.db"
check "生产模板：说明了剔除 OKX 的写法" grep -q 'binance,bybit' "${OPS_DIR}/.env.example"
for file in "${OPS_DIR}/.env.example" "${OPS_DIR}/dev.env.example" "${OPS_DIR}/compose.yml" "${REPO_DIR}/Makefile" "${REPO_DIR}/README.md"; do
  check_not "$(basename "${file}")：没有完整的钱包地址" grep -Eqi '0x[0-9a-f]{40}' "${file}"
done

chain_settings_ok() {
  # chain_settings_ok <python 表达式>：导入生成的文件后装载 chain.config.Settings，st 是装载结果。
  # 先清掉继承来的同类变量，保证结果只取决于模板。
  env -u NOTIFY_TELEGRAM_BOT_TOKEN -u NOTIFY_TELEGRAM_CHAT_ID -u NOTIFY_FEISHU_WEBHOOK \
    -u NOTIFY_FEISHU_SECRET -u NOTIFY_WECOM_WEBHOOK -u NOTIFY_MIN_SEVERITY \
    bash -c '
      set -euo pipefail
      for name in $(env | grep -oE "^CHAIN_[A-Z0-9_]+" || true); do unset "${name}"; done
      set -a; . "$1"; set +a
      LOG_LEVEL=CRITICAL "$2" -c "
import sys
from chain.config import Settings
st = Settings()
fields = Settings.model_fields
sys.exit(0 if eval(sys.argv[1]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
" "$3"
    ' _ "${GENERATED}" "${MARKET_PYTHON}" "$1"
}
if [ -x "${MARKET_PYTHON}" ]; then
  check "生成的文件能被 chain 配置装载" chain_settings_ok "True"
  check "开发模板写的取值与 chain 代码里的默认值一致" \
    chain_settings_ok "all(getattr(st, n) == fields[n].default for n in ('db_url', 'symbol', 'interval_s', 'cex_interval_s', 'cex_venues', 'hl_enabled', 'retention_days', 'status_path', 'rules_dir', 'http_proxy'))"
  check "chain 默认不启用任何推送渠道" \
    chain_settings_ok "(st.notify_telegram_bot_token, st.notify_feishu_webhook, st.notify_wecom_webhook) == (None, None, None)"
fi

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
