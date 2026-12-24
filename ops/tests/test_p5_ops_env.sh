#!/usr/bin/env bash
# 运维告警（P5）的部署配置：RELAY_OPS_* 在两份模板与 compose.yml 里齐全且一致、密钥一律留空、
# 能被中继的配置装载，以及备份任务与中继看的是同一个状态文件。
# compose 部分只用 `docker compose config` 解析，不需要 Docker 守护进程；没有 docker 命令行时跳过那一段。
# 用法：bash ops/tests/test_p5_ops_env.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p5-ops-env-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly COMPOSE="${OPS_DIR}/compose.yml"
readonly PROD="${OPS_DIR}/.env.example"
readonly DEV="${OPS_DIR}/dev.env.example"
readonly OPS_VARS='RELAY_OPS_[A-Z0-9_]+'
readonly SECRETS="RELAY_OPS_TELEGRAM_BOT_TOKEN RELAY_OPS_TELEGRAM_CHAT_ID RELAY_OPS_FEISHU_WEBHOOK
  RELAY_OPS_FEISHU_SECRET RELAY_OPS_WECOM_WEBHOOK RELAY_OPS_HEARTBEAT_URL"

for name in $(env | grep -oE '^(RELAY|BACKUP|NOTIFY)_[A-Z0-9_]+' || true); do unset "${name}"; done

# ---------------------------------------------------------------- 模板
# 状态文件的路径由 compose 写死，不进生产模板；开发模板里连同它一起列出。
readonly PROD_NAMES="RELAY_OPS_ENABLED RELAY_OPS_FEISHU_SECRET RELAY_OPS_FEISHU_WEBHOOK RELAY_OPS_HEARTBEAT_URL RELAY_OPS_HTTP_PROXY RELAY_OPS_TELEGRAM_BOT_TOKEN RELAY_OPS_TELEGRAM_CHAT_ID RELAY_OPS_WECOM_WEBHOOK"
prod_names="$(assigned_names "${PROD}" "${OPS_VARS}")"
check "生产模板：恰好是这几个 RELAY_OPS_*（实际：${prod_names:-无}）" test "${prod_names}" = "${PROD_NAMES}"
for name in ${SECRETS}; do
  check "生产模板：${name} 留空" grep -qx "${name}=" "${PROD}"
  check_not "开发模板：${name} 不带取值" grep -Eq "^#? ?${name}=.+" "${DEV}"
done
check "生产模板：默认启用" test "$(value_of "${PROD}" RELAY_OPS_ENABLED)" = true
for file in "${PROD}" "${DEV}"; do
  check "$(basename "${file}")：提醒用单独的机器人" grep -q '单独.*机器人' "${file}"
  check "$(basename "${file}")：写了自检命令" grep -q 'admin ops-test --channel' "${file}"
done

# ---------------------------------------------------------------- 由开发模板生成的文件
load_relay() {
  # load_relay <env 文件> <python 表达式>：st 是中继装载出的配置。
  env -i PATH="${PATH}" HOME="${HOME}" bash -c '
    set -euo pipefail; set -a; . "$1"; set +a
    LOG_LEVEL=CRITICAL "$2" -c "
import sys
from relay.config import load_settings
st = load_settings()
sys.exit(0 if eval(sys.argv[1]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
" "$3"
  ' _ "$1" "${P4_PYTHON}" "$2"
}
check "开发模板能生成本地环境变量文件" bash "${OPS_DIR}/gen-dev-env.sh" "${DEV}" "${WORK}/dev.env"
if [ -x "${P4_PYTHON}" ]; then
  check "本地默认不推送，也不发心跳" \
    load_relay "${WORK}/dev.env" "st.ops_channels() == () and st.ops_heartbeat_url is None"
else
  printf '跳过：没有 %s，未做中继配置的装载检查\n' "${P4_PYTHON}"
fi

check "make test-ops 与 lint-ops 带上本期的两个脚本" \
  test "$(grep -cE '^[[:space:]]bash (-n )?ops/tests/test_p5_(backup_status|ops_env)\.sh$' "${REPO_DIR}/Makefile")" = 4

# ---------------------------------------------------------------- compose
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  printf '跳过 compose 部分：没有 docker compose 命令行\n'
  finish
  exit
fi

render() {
  # render <env 文件>
  docker compose -f "${COMPOSE}" --env-file "$1" --profile tools config --format json >"${WORK}/config.json"
}

expr_ok() {
  # expr_ok <python 表达式>：s 是各服务，relay / backup 是两个容器的环境变量。
  python3 - "${WORK}/config.json" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    c = json.load(fh)
s = c["services"]
relay, backup = (s[name]["environment"] for name in ("relay", "backup"))
sys.exit(0 if eval(f"({sys.argv[2]})") else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

container_env() {
  # container_env <输出文件>：把中继容器的环境写成可以导入的文件。
  python3 - "${WORK}/config.json" "$1" <<'PY'
import json
import shlex
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    env = json.load(fh)["services"]["relay"]["environment"]
fake = "test-only-" + "0" * 32
env |= {"RELAY_INGEST_SECRET": fake, "RELAY_CODE_PEPPER": fake + "1"}
with open(sys.argv[2], "w", encoding="utf-8") as out:
    out.writelines(f"{k}={shlex.quote(str(v))}\n" for k, v in env.items() if v is not None)
PY
}

check "用模板能解析 compose" render "${PROD}"
readonly STATUS_FILE="backup.status.json"
check "备份写的与中继读的是同一个卷里的同一个文件" expr_ok "
  relay['RELAY_OPS_BACKUP_STATUS_PATH'] == '/data/${STATUS_FILE}'
  and backup['BACKUP_STATUS_PATH'] == '/data/relay/${STATUS_FILE}'
  and [v['source'] for v in s['relay']['volumes'] if v['target'] == '/data'] == ['relay_data']
  and [v['source'] for v in s['backup']['volumes'] if v['target'] == '/data/relay'] == ['relay_data']"
check "备份容器对那个卷可写" \
  expr_ok "not any(v.get('read_only') for v in s['backup']['volumes'] if v['target'] == '/data/relay')"
check "中继认得宿主机上的代理（host.docker.internal）" expr_ok "'host-gateway' in str(s['relay'].get('extra_hosts'))"
check "中继所在的 edge 网络能出网" expr_ok "'edge' in s['relay']['networks'] and not c['networks']['edge'].get('internal')"
check "其他容器拿不到运维机器人的密钥" expr_ok "
  not [n for n, svc in s.items() if n != 'relay' and any(k.startswith('RELAY_OPS_') for k in (svc.get('environment') or {}))]"

names="$(python3 - "${WORK}/config.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    env = json.load(fh)["services"]["relay"]["environment"]
print(" ".join(sorted(k for k in env if k.startswith("RELAY_OPS_"))))
PY
)"
if [ -x "${P4_PYTHON}" ]; then
  wanted="$("${P4_PYTHON}" -c '
from relay.opsalert.settings import OpsSettings
print(" ".join(sorted(f"RELAY_{name.upper()}" for name in OpsSettings.model_fields)))')"
  check "中继读取的变量一个不漏地传进容器" same "${names}" "${wanted}"
  container_env "${WORK}/container.env"
  check "什么都不填时：启用判断、没有渠道、没有心跳" load_relay "${WORK}/container.env" \
    "st.ops_enabled and st.ops_channels() == () and st.ops_heartbeat_url is None and st.ops_http_proxy is None"
fi

grep -vE "^#? ?(${OPS_VARS})=" "${PROD}" >"${WORK}/before.env"
cp "${WORK}/config.json" "${WORK}/template.json"
check "升级前的 ops/.env（没有任何 RELAY_OPS_*）照样能解析" render "${WORK}/before.env"
check "解析结果与新模板逐字节相同" cmp -s "${WORK}/config.json" "${WORK}/template.json"

{
  cat "${WORK}/before.env"
  cat <<ENV
RELAY_OPS_TELEGRAM_BOT_TOKEN=000000:TEST-ONLY-NOT-A-REAL-TOKEN
RELAY_OPS_TELEGRAM_CHAT_ID=-1000000000001
RELAY_OPS_HTTP_PROXY=http://host.docker.internal:1080
RELAY_OPS_HEARTBEAT_URL=https://beat.invalid/ping/test-only
ENV
} >"${WORK}/filled.env"
check "填好后能解析" render "${WORK}/filled.env"
if [ -x "${P4_PYTHON}" ]; then
  container_env "${WORK}/container.env"
  check "填的渠道、代理与心跳都到了中继" load_relay "${WORK}/container.env" \
    "st.ops_channels() == ('telegram',) and st.ops_http_proxy and st.ops_heartbeat_url is not None"
fi

finish
