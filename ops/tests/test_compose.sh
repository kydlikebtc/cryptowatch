#!/usr/bin/env bash
# ops/compose.yml 的黑盒测试：只用 `docker compose config` 解析（不需要 Docker 守护进程），
# 再核对 P1 的 market 服务与备份任务的关键属性，以及 P2 的推送变量（NOTIFY_*）。
# 没有 docker 命令行时整体跳过。测试里出现的令牌与 webhook 都是一眼可辨的假值，不会被发往任何地方。
# 用法：bash ops/tests/test_compose.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPS_DIR="${SCRIPT_DIR}/.."
REPO_DIR="${OPS_DIR}/.."
# 把解析出的容器环境交给服务配置做装载检查时用；没有虚拟环境则跳过那几项。
MARKET_PYTHON="${MARKET_PYTHON:-${REPO_DIR}/.venv/bin/python}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/compose-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

# compose 解析时进程环境优先于 --env-file：先清掉，免得本机导出的推送变量影响结果（也避免真实令牌进测试输出）。
NOTIFY_VARS="NOTIFY_FEISHU_SECRET NOTIFY_FEISHU_WEBHOOK NOTIFY_MIN_SEVERITY NOTIFY_TELEGRAM_BOT_TOKEN NOTIFY_TELEGRAM_CHAT_ID NOTIFY_WECOM_WEBHOOK"
for name in ${NOTIFY_VARS}; do unset "${name}"; done

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  printf '跳过：没有 docker compose 命令行\n'
  exit 0
fi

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

render() {
  # render <env 文件> <输出 json>
  docker compose -f "${OPS_DIR}/compose.yml" --env-file "$1" --profile tools config --format json >"$2"
}

expr_ok() {
  # expr_ok <python 表达式>：c 是解析后的 compose，s 是 services；表达式为真则成功。
  python3 - "${WORK}/config.json" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    c = json.load(fh)
s = c["services"]
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

settings_ok() {
  # settings_ok <python 表达式>：把解析结果里 market 容器的环境变量原样交给 market.config.Settings 装载，
  # st 是装载结果；表达式为真则成功。模板里的写入密钥是占位值（服务按设计会拒绝），这里换成测试用的假值。
  "${MARKET_PYTHON}" - "${WORK}/config.json" "$1" <<'PY'
import json
import os
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    container_env = json.load(fh)["services"]["market"]["environment"]
for key in [k for k in os.environ if k.startswith(("NOTIFY_", "MARKET_", "RELAY_"))]:
    del os.environ[key]
os.environ.update({k: "" if v is None else str(v) for k, v in container_env.items()})
os.environ["RELAY_INGEST_SECRET"] = "test-only-" + "0" * 32
os.environ["LOG_LEVEL"] = "CRITICAL"

from market.config import Settings  # noqa: E402 - 必须在环境变量就绪之后导入

st = Settings()
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

check "模板占位值能解析 compose" render "${OPS_DIR}/.env.example" "${WORK}/config.json"

# ---------------------------------------------------------------- market 服务
check "存在 market 服务" expr_ok "'market' in s"
check "入口是 python -m market run" expr_ok "s['market']['command'] == ['python', '-m', 'market', 'run']"
check "与 squeeze 同在 ingest 与 egress 网络" \
  expr_ok "set(s['market']['networks']) == set(s['squeeze']['networks']) == {'ingest', 'egress'}"
check "不在 edge 网络" expr_ok "'edge' not in s['market']['networks']"
check "不映射任何端口" expr_ok "not s['market'].get('ports')"
check "ingest 网络上有固定地址" expr_ok "s['market']['networks']['ingest']['ipv4_address'] == '172.30.20.21'"
check "固定地址与 squeeze 不同" \
  expr_ok "s['market']['networks']['ingest']['ipv4_address'] != s['squeeze']['networks']['ingest']['ipv4_address']"
check "中继白名单同时放行 squeeze 与 market" \
  expr_ok "s['relay']['environment']['RELAY_INGEST_ALLOW_IPS'].split(',') == ['172.30.20.20', '172.30.20.21']"
check "写入口地址指向中继" expr_ok "s['market']['environment']['RELAY_INGEST_URL'] == 'http://relay:8081'"
check "与 squeeze 用同一个写入口地址" \
  expr_ok "s['market']['environment']['RELAY_INGEST_URL'] == s['squeeze']['environment']['RELAY_INGEST_URL']"
check "等中继 healthy 后再启动" expr_ok "s['market']['depends_on']['relay']['condition'] == 'service_healthy'"
check "有自己的数据卷" \
  expr_ok "[v['source'] for v in s['market']['volumes'] if v['target'] == '/data'] == ['market_data']"
check "数据卷不与 squeeze 共用" \
  expr_ok "not {v['source'] for v in s['market']['volumes']} & {v['source'] for v in s['squeeze']['volumes']}"
check "声明了 market_data 卷" expr_ok "'market_data' in c['volumes']"
check "库落在数据卷里" expr_ok "s['market']['environment']['MARKET_DB_URL'] == 'sqlite:////data/market.db'"
check "规格第 8 节的变量都传进容器" \
  expr_ok "{'MARKET_DB_URL', 'MARKET_SYMBOL', 'MARKET_HTTP_PROXY', 'MARKET_INTERVAL_S', 'MARKET_OPTIONS_INTERVAL_S', 'MARKET_MACRO_INTERVAL_S', 'RELAY_INGEST_URL', 'RELAY_INGEST_SECRET'} <= set(s['market']['environment'])"
check "默认值与规格一致" \
  expr_ok "[s['market']['environment'][k] for k in ('MARKET_SYMBOL', 'MARKET_INTERVAL_S', 'MARKET_OPTIONS_INTERVAL_S', 'MARKET_MACRO_INTERVAL_S')] == ['BTC', '60', '300', '3600']"
check "健康检查启用且调用探活脚本" \
  expr_ok "not s['market']['healthcheck'].get('disable') and 'market-healthcheck.py' in ' '.join(s['market']['healthcheck']['test'])"
check "探活脚本看的是 market 自己写的状态文件" \
  expr_ok "s['market']['environment']['MARKET_HEALTH_STATUS_PATH'] == s['market']['environment']['MARKET_STATUS_PATH'] == '/data/market.status.json'"
check "探活阈值来自配置" expr_ok "s['market']['environment']['MARKET_HEALTH_MAX_AGE_S'] == '300'"
check "设置了优雅停止超时" expr_ok "s['market']['stop_grace_period'] == '30s'"
check "沿用容器加固（只读根、丢弃全部 capabilities）" \
  expr_ok "s['market']['read_only'] is True and s['market']['cap_drop'] == ['ALL']"
check "与中继、squeeze 用同一个镜像" expr_ok "s['market']['image'] == s['squeeze']['image'] == s['relay']['image']"

# ---------------------------------------------------------------- P2：推送渠道变量（规格第 8 节）
menv="s['market']['environment']"
check "规格第 8 节的六个 NOTIFY_* 都传进 market 容器" \
  expr_ok "{k for k in ${menv} if k.startswith('NOTIFY_')} == set('${NOTIFY_VARS}'.split())"
check "模板默认：五个渠道变量全部为空（渠道都不启用）" \
  expr_ok "all(${menv}[k] == '' for k in '${NOTIFY_VARS}'.split() if k != 'NOTIFY_MIN_SEVERITY')"
check "模板默认：最低严重度为 warn" expr_ok "${menv}['NOTIFY_MIN_SEVERITY'] == 'warn'"
check "推送密钥只给 market，其他服务拿不到" \
  expr_ok "not [n for n, svc in s.items() if n != 'market' and any(k.startswith('NOTIFY_') for k in (svc.get('environment') or {}))]"
check "market 在 egress 网络上（推送要访问外网）" expr_ok "'egress' in s['market']['networks']"

template_notify="$(grep -oE '^#? ?NOTIFY_[A-Z0-9_]+=' "${OPS_DIR}/.env.example" | tr -d '# =' | LC_ALL=C sort -u | tr '\n' ' ' || true)"
compose_notify="$(grep -oE '\$\{NOTIFY_[A-Z0-9_]+' "${OPS_DIR}/compose.yml" | tr -d '${' | LC_ALL=C sort -u | tr '\n' ' ' || true)"
config_notify="$(grep -oE 'validation_alias="NOTIFY_[A-Z0-9_]+"' "${REPO_DIR}/services/market/src/market/config.py" |
  grep -oE 'NOTIFY_[A-Z0-9_]+' | LC_ALL=C sort -u | tr '\n' ' ' || true)"
same_names() {
  # same_names <名单 A> <名单 B>：两份名单都非空且完全相同。
  test -n "$1" && test "$1" = "$2"
}
check "模板与 compose 的 NOTIFY_* 变量集合一致（模板：${template_notify:-无}）" \
  same_names "${template_notify}" "${compose_notify}"
check "compose 传入的 NOTIFY_* 与 market 配置读取的一致（配置：${config_notify:-无}）" \
  same_names "${config_notify}" "${compose_notify}"

if [ -x "${MARKET_PYTHON}" ]; then
  check "模板默认值能被服务配置装载，且没有启用任何渠道" \
    settings_ok "st.notify_channels() == () and st.notify_min_severity == 'warn'"
else
  printf '跳过：没有 %s，未做服务配置的装载检查\n' "${MARKET_PYTHON}"
fi

# 升级前的 ops/.env 里没有任何 NOTIFY_* 行：不能因此起不来。
grep -v '^NOTIFY_' "${OPS_DIR}/.env.example" >"${WORK}/nonotify.env"
check "没有任何 NOTIFY_* 行的旧 ops/.env 照样能解析" render "${WORK}/nonotify.env" "${WORK}/config.json"
check "此时渠道全部为空、最低严重度回落到 warn" \
  expr_ok "[${menv}[k] for k in sorted('${NOTIFY_VARS}'.split())] == ['', '', 'warn', '', '', '']"

{
  cat "${WORK}/nonotify.env"
  printf 'NOTIFY_MIN_SEVERITY=\n'
} >"${WORK}/blank-severity.env"
check "NOTIFY_MIN_SEVERITY 留空时能解析" render "${WORK}/blank-severity.env" "${WORK}/config.json"
check "留空的最低严重度按 warn 处理（服务不接受空串）" expr_ok "${menv}['NOTIFY_MIN_SEVERITY'] == 'warn'"

# 填满三个渠道：全部是假值（.invalid 是保留的不可解析域名），只验证取值原样传进容器。
{
  cat "${WORK}/nonotify.env"
  cat <<'ENV'
NOTIFY_TELEGRAM_BOT_TOKEN=000000:TEST-not-a-real-token
NOTIFY_TELEGRAM_CHAT_ID=-1000000000000
NOTIFY_FEISHU_WEBHOOK=https://feishu.example.invalid/hook/test-not-real
NOTIFY_FEISHU_SECRET=test-not-a-real-secret
NOTIFY_WECOM_WEBHOOK=https://wecom.example.invalid/send?key=test-not-real
NOTIFY_MIN_SEVERITY=alert
ENV
} >"${WORK}/notify.env"
check "填了三个渠道的变量能解析" render "${WORK}/notify.env" "${WORK}/config.json"
check "带冒号的令牌与负数的 chat id 原样传入" \
  expr_ok "(${menv}['NOTIFY_TELEGRAM_BOT_TOKEN'], ${menv}['NOTIFY_TELEGRAM_CHAT_ID']) == ('000000:TEST-not-a-real-token', '-1000000000000')"
check "带查询串的 webhook 地址原样传入" \
  expr_ok "(${menv}['NOTIFY_WECOM_WEBHOOK'], ${menv}['NOTIFY_FEISHU_WEBHOOK']) == ('https://wecom.example.invalid/send?key=test-not-real', 'https://feishu.example.invalid/hook/test-not-real')"
check "飞书签名密钥与最低严重度可覆盖" \
  expr_ok "(${menv}['NOTIFY_FEISHU_SECRET'], ${menv}['NOTIFY_MIN_SEVERITY']) == ('test-not-a-real-secret', 'alert')"
if [ -x "${MARKET_PYTHON}" ]; then
  check "填满后服务配置识别出三个渠道与新的最低严重度" \
    settings_ok "st.notify_channels() == ('telegram', 'feishu', 'wecom') and st.notify_min_severity == 'alert' and st.notify_telegram_chat_id == '-1000000000000'"
fi
check "恢复为模板默认的解析结果" render "${OPS_DIR}/.env.example" "${WORK}/config.json"

# ---------------------------------------------------------------- 备份任务
check "备份任务挂载 market 数据卷" \
  expr_ok "[v['target'] for v in s['backup']['volumes'] if v['source'] == 'market_data'] == ['/data/market']"
check "备份任务知道 market 库路径" \
  expr_ok "s['backup']['environment']['MARKET_DB_PATH'] == '/data/market/market.db'"

# ---------------------------------------------------------------- 变量覆盖与必填
sed -e 's/^MARKET_INGEST_IP=.*/MARKET_INGEST_IP=172.30.20.99/' \
  -e 's/^MARKET_INTERVAL_S=.*/MARKET_INTERVAL_S=30/' \
  -e 's/^MARKET_STOP_GRACE_PERIOD=.*/MARKET_STOP_GRACE_PERIOD=45s/' \
  "${OPS_DIR}/.env.example" >"${WORK}/override.env"
check "覆盖后的变量能解析" render "${WORK}/override.env" "${WORK}/config.json"
check "改 MARKET_INGEST_IP 后容器地址与白名单一起变" \
  expr_ok "s['market']['networks']['ingest']['ipv4_address'] == '172.30.20.99' and s['relay']['environment']['RELAY_INGEST_ALLOW_IPS'].endswith(',172.30.20.99')"
check "MARKET_INTERVAL_S 可覆盖" expr_ok "s['market']['environment']['MARKET_INTERVAL_S'] == '30'"
check "优雅停止超时可覆盖" expr_ok "s['market']['stop_grace_period'] == '45s'"

grep -v '^RELAY_INGEST_SECRET=' "${OPS_DIR}/.env.example" >"${WORK}/nosecret.env"
check_not "缺少 RELAY_INGEST_SECRET 时拒绝解析" \
  env -u RELAY_INGEST_SECRET bash -c "docker compose -f '${OPS_DIR}/compose.yml' --env-file '${WORK}/nosecret.env' config --quiet"

# 模板里的每个 MARKET_* 变量都必须真的被 compose 用到，避免模板与 compose 漂移。
missing=""
for name in $(grep -oE '^#? ?MARKET_[A-Z0-9_]+=' "${OPS_DIR}/.env.example" | tr -d '# =' | sort -u); do
  if ! grep -q "\${${name}[:}-]" "${OPS_DIR}/compose.yml"; then missing="${missing} ${name}"; fi
done
check "模板里的 MARKET_* 变量都被 compose 引用（未引用：${missing:-无}）" test -z "${missing}"

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
