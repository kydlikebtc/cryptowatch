#!/usr/bin/env bash
# ops/compose.yml 里 P6 部分的黑盒测试：部署后用文件调参（env_file、规则目录、内存上限）、只读链上库、
# 备份的附加项，以及不配这些新选项时与原来一致。只用 `docker compose config` 解析，不需要 Docker 守护进程。
# compose 与模板先复制到临时目录再用：本机 ops/ 下自己的 .env.* 与规则文件不会影响结果。
# 用法：bash ops/tests/test_p6_compose.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/p6-compose-test.XXXXXX")" && pwd -P)"
trap 'rm -rf "${WORK}"' EXIT
readonly DEPLOY="${WORK}/ops"
readonly TEMPLATE="${DEPLOY}/.env.example"
readonly CONFIG="${WORK}/config.json"
readonly DOCKERFILE="${OPS_DIR}/docker/Dockerfile.python"
readonly CALC="('market', 'squeeze', 'chain')"

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  printf '跳过：没有 docker compose 命令行\n'
  exit 0
fi

# compose 解析时进程环境优先于 --env-file：先清掉本机导出的同类变量。
for name in $(env | grep -oE '^(RELAY|MARKET|SQUEEZE|CHAIN|RESEARCH|BACKUP|NOTIFY)_[A-Z0-9_]+' || true); do unset "${name}"; done

mkdir -p "${DEPLOY}/rules" "${DEPLOY}/hooks"
cp "${OPS_DIR}/compose.yml" "${OPS_DIR}/.env.example" "${DEPLOY}/"

render() {
  # render <env 文件> [输出 json]
  docker compose -f "${DEPLOY}/compose.yml" --env-file "$1" --profile tools config --format json >"${2:-${CONFIG}}"
}

with_lines() {
  # with_lines <KEY=VALUE…>：模板去掉这些变量原有的行、换上给的，写进 ops/.env 并解析。
  local line
  cp "${TEMPLATE}" "${DEPLOY}/.env"
  for line in "$@"; do
    grep -v "^${line%%=*}=" "${DEPLOY}/.env" >"${DEPLOY}/.env.next"
    mv "${DEPLOY}/.env.next" "${DEPLOY}/.env"
    printf '%s\n' "${line}" >>"${DEPLOY}/.env"
  done
  render "${DEPLOY}/.env"
}

expr_ok() {
  # expr_ok <python 表达式>：c 是解析后的 compose，s 是 services，e(服务) 是它的环境变量；表达式为真则成功。
  python3 - "${CONFIG}" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    c = json.load(fh)
s = c["services"]
e = lambda name: s[name].get("environment") or {}  # noqa: E731
mounts = lambda name: {v["target"]: v for v in s[name].get("volumes") or []}  # noqa: E731
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

have_python=1
if [ ! -x "${P4_PYTHON}" ]; then
  have_python=0
  printf '跳过：没有 %s，未做服务配置与规则文件的装载检查\n' "${P4_PYTHON}"
fi

# ---------------------------------------------------------------- 什么都不配：与原来一致
check "模板能解析，一个 .env.* 都没有也不报错" render "${TEMPLATE}"
check "内存默认不限（解析结果里没有上限）" expr_ok "not [n for n, svc in s.items() if svc.get('mem_limit')]"
check "默认不读链上库、不用自己的规则文件" \
  expr_ok "e('market')['MARKET_CHAIN_DB_URL'] == '' and all(e(n)[k] == '' for n, k in (('market', 'MARKET_RULES_PATH'), ('market', 'MARKET_STRUCTURE_RULES_PATH'), ('market', 'MARKET_SENTINEL_RULES_PATH'), ('market', 'MARKET_MACRO_SENTINEL_RULES_PATH'), ('market', 'MARKET_P4_RULES_DIR'), ('squeeze', 'SQUEEZE_RULES_PATH'), ('chain', 'CHAIN_RULES_DIR')))"
check "备份默认不联网、不带原始快照归档、没有收尾命令" \
  expr_ok "s['backup']['network_mode'] == 'none' and (e('backup')['BACKUP_MARKET_RAW'], e('backup')['BACKUP_AFTER_COMMAND']) == ('0', '')"
cp "${CONFIG}" "${WORK}/template.json"
readonly P6_VARS='MARKET_(BACKFILL_DAYS|COINBASE_BACKFILL_DAYS|RAW_ARCHIVE_[A-Z_]+|CHAIN_DB_URL|WATCHDOG_STALL_S|RULES_PATH|STRUCTURE_RULES_PATH|SENTINEL_RULES_PATH|MACRO_SENTINEL_RULES_PATH)|CHAIN_(WATCHDOG_STALL_S|LIQ_CALIBRATE_INTERVAL_S|CONTEXT_MAX_AGE_S)|SQUEEZE_(WATCHDOG_STALL_S|INPUTS_[A-Z_]+|RULES_PATH)|RELAY_(LOGIN_RESERVED_LIMIT|INGEST_ACCESS_LOG|BLOCKS_ACCESS_LOG)|[A-Z]+_MEM_LIMIT|BACKUP_(MARKET_RAW|AFTER_[A-Z_]+|NETWORK_MODE)'
grep -vE "^(${P6_VARS})=" "${TEMPLATE}" >"${WORK}/before.env"
check "升级前的 ops/.env（没有任何 P6 变量）照样能解析" render "${WORK}/before.env"
check "解析结果与新模板逐字节相同" cmp -s "${CONFIG}" "${WORK}/template.json"

# 模板与 compose 引用的变量必须是同一批（注释掉的示例行也算）：少写一边，部署的人就不知道能调它，或者调了没用。
# compose 里不带 ${} 的透传只有 RELAY_ADMIN_TOKEN 一个，单独补上。
compose_names="$({
  sed 's/#.*//' "${DEPLOY}/compose.yml" | grep -oE '\$\{[A-Z][A-Z0-9_]+' | tr -d '${'
  printf 'RELAY_ADMIN_TOKEN\n'
} | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//')"
check "模板与 compose 引用的变量恰好是同一批" same "$(assigned_names "${TEMPLATE}" '[A-Z][A-Z0-9_]+')" "${compose_names}"

# ---------------------------------------------------------------- 规格 1.10 的变量：都传到对应的服务，缺省值与规格一致
SPEC="market MARKET_BACKFILL_DAYS 98
market MARKET_RAW_ARCHIVE_DB_URL sqlite:////data/market_raw.db
market MARKET_RAW_ARCHIVE_INTERVAL_S 3600
market MARKET_RAW_ARCHIVE_DAYS 400
market MARKET_COINBASE_BACKFILL_DAYS 30
market MARKET_CHAIN_DB_URL
market MARKET_WATCHDOG_STALL_S 900
chain CHAIN_WATCHDOG_STALL_S 900
squeeze SQUEEZE_WATCHDOG_STALL_S 3600
chain CHAIN_LIQ_CALIBRATE_INTERVAL_S 86400
chain CHAIN_CONTEXT_MAX_AGE_S 600
squeeze SQUEEZE_INPUTS_INTERVAL_S 3600
squeeze SQUEEZE_INPUTS_DAYS 180
squeeze SQUEEZE_BENCHFILL_INTERVAL_S 21600
relay RELAY_LOGIN_RESERVED_LIMIT 60
relay RELAY_INGEST_ACCESS_LOG false
relay RELAY_BLOCKS_ACCESS_LOG false"
overrides=()
while read -r service name value; do
  check "${name} 传进 ${service}，缺省是「${value}」" expr_ok "e('${service}')['${name}'] == '${value}'"
  case "${name}" in
    *_DB_URL) overrides+=("${name}=sqlite:////data/other.db") ;;
    RELAY_INGEST_ACCESS_LOG | RELAY_BLOCKS_ACCESS_LOG) overrides+=("${name}=true") ;;
    *) overrides+=("${name}=4321") ;;
  esac
done <<<"${SPEC}"
check "全部改掉后能解析" with_lines "${overrides[@]}"
while read -r service name value; do
  check "${name} 能在 ops/.env 里改" expr_ok "e('${service}')['${name}'] in ('4321', 'true', 'sqlite:////data/other.db')"
done <<<"${SPEC}"
with_lines MARKET_RAW_ARCHIVE_DB_URL=
check "归档库地址留空能一路传成空串（不归档），不会被缺省值顶掉" expr_ok "e('market')['MARKET_RAW_ARCHIVE_DB_URL'] == ''"

config_gaps() {
  # config_gaps：对照各服务的 config.py，逐行打印对不上的变量；一个新变量都还没加时打印「未接入」。
  # 归档库的地址有意不同：代码里的默认值是相对路径，容器里落在只读的根文件系统上。
  "${P4_PYTHON}" - "${SPEC}" <<'PY'
import importlib
import sys

rows = [(line.split() + [""])[:3] for line in sys.argv[1].splitlines()]
known, gaps = 0, []
for service, name, value in rows:
    cls = importlib.import_module(f"{service}.config").Settings
    prefix = cls.model_config.get("env_prefix") or ""
    fields = {str(f.validation_alias or prefix + n).upper(): f for n, f in cls.model_fields.items()}
    if name not in fields:
        gaps.append(f"{service} 的配置不认得 {name}")
        continue
    known += name != "MARKET_BACKFILL_DAYS"  # 这一个原来就有，不说明新变量已经加上
    default = fields[name].default
    text = {None: "", True: "true", False: "false"}.get(default, str(default))
    if text != value and not name.endswith("_ARCHIVE_DB_URL"):
        gaps.append(f"{name} 代码里默认 {text}，compose 里是 {value}")
print("未接入" if known == 0 else "\n".join(gaps))
PY
}
if [ "${have_python}" -eq 1 ]; then
  gaps="$(config_gaps)"
  if [ "${gaps}" = "未接入" ]; then
    printf '跳过：各服务的 config.py 还没有规格 1.10 的新变量，未核对名字与默认值\n'
  else
    check "各服务的配置都认得这些变量，默认值相同（对不上的：${gaps:-无}）" test -z "${gaps}"
  fi
fi

# ---------------------------------------------------------------- 每个服务自己的变量文件
FAKE="test-only-not-a-real-secret-000000000000"
cat >"${DEPLOY}/.env.market" <<ENV
MARKET_HTTP_TIMEOUT_S=17
MARKET_INTERVAL_S=5
MARKET_DB_URL=sqlite:////elsewhere/market.db
RELAY_INGEST_SECRET=${FAKE}
ENV
printf 'CHAIN_HTTP_MAX_RETRIES=7\nCHAIN_DB_URL=sqlite:////elsewhere/chain.db\n' >"${DEPLOY}/.env.chain"
printf 'SQUEEZE_PUBLISH_RETRIES=9\nSQUEEZE_DB_URL=sqlite:////elsewhere/squeeze.db\n' >"${DEPLOY}/.env.squeeze"
printf '%s\n' "SYNC_TOKEN='pa\$word \$HOME'" BACKUP_DIR=/elsewhere >"${DEPLOY}/.env.backup"
check "有了这些文件后能解析" with_lines MARKET_INTERVAL_S=61
check "compose 没列出的变量各自传进那一个服务" \
  expr_ok "(e('market')['MARKET_HTTP_TIMEOUT_S'], e('chain')['CHAIN_HTTP_MAX_RETRIES'], e('squeeze')['SQUEEZE_PUBLISH_RETRIES']) == ('17', '7', '9')"
check "别的服务拿不到" \
  expr_ok "not [n for n, svc in s.items() for k in e(n) if (k, n) in {(k2, n2) for k2, own in (('MARKET_HTTP_TIMEOUT_S', 'market'), ('CHAIN_HTTP_MAX_RETRIES', 'chain'), ('SQUEEZE_PUBLISH_RETRIES', 'squeeze'), ('SYNC_TOKEN', 'backup')) for n2 in s if n2 != own}]"
check "两边都写时以 ops/.env 为准" expr_ok "e('market')['MARKET_INTERVAL_S'] == '61'"
check "数据库路径与密钥改不掉" \
  expr_ok "(e('market')['MARKET_DB_URL'], e('chain')['CHAIN_DB_URL'], e('squeeze')['SQUEEZE_DB_URL'], e('backup')['BACKUP_DIR']) == ('sqlite:////data/market.db', 'sqlite:////data/chain.db', 'sqlite:////data/squeeze.db', '/backup') and '${FAKE}' not in str(c)"
check "收尾命令的凭据用单引号括起来时原样传入" expr_ok "e('backup')['SYNC_TOKEN'].replace('\$\$', '\$') == 'pa\$word \$HOME'"
check "没有哪个服务拿到整份 ops/.env" \
  expr_ok "not [n for n in s if n != 'relay' and n != 'backup' and 'RELAY_CODE_PEPPER' in e(n)] and not [n for n in s if n != 'caddy' and 'ACME_EMAIL' in e(n)]"
rm -f "${DEPLOY}"/.env.market "${DEPLOY}"/.env.chain "${DEPLOY}"/.env.squeeze "${DEPLOY}"/.env.backup

# ---------------------------------------------------------------- 内存上限
check "给了内存上限能解析" with_lines MARKET_MEM_LIMIT=512m CHAIN_MEM_LIMIT=2g
check "只有写了的服务有上限，大小正确" \
  expr_ok "{n: int(svc['mem_limit']) for n, svc in s.items() if svc.get('mem_limit')} == {'market': 512 * 1024**2, 'chain': 2 * 1024**3}"

# ---------------------------------------------------------------- 只读链上库
check "打开后能解析" with_lines MARKET_CHAIN_DB_URL=sqlite:////chain/chain.db
check "库地址落在只读挂载的 chain 数据卷里，文件名与 chain 写的相同" \
  expr_ok "mounts('market')['/chain']['source'] == 'chain_data' and mounts('market')['/chain']['read_only'] is True and e('market')['MARKET_CHAIN_DB_URL'] == e('chain')['CHAIN_DB_URL'].replace('/data/', '/chain/')"
check "镜像里建好了 /chain，属主是服务的用户（首次部署由 market 先挂到这个空卷）" \
  grep -Eq '^ *(RUN|&&) install -d -o app -g app .*/chain( |$)' "${DOCKERFILE}"

# ---------------------------------------------------------------- 自己的规则文件
check "三个计算侧服务都把同一个宿主机目录只读挂在 /rules" \
  expr_ok "all((mounts(n)['/rules']['type'], mounts(n)['/rules']['read_only'], mounts(n)['/rules']['source']) == ('bind', True, '${DEPLOY}/rules') for n in ${CALC})"
for dir in rules hooks; do
  check "仓库里有 ops/${dir}（没有的话 Docker 会以 root 建一个）" test -f "${OPS_DIR}/${dir}/.gitignore"
  check "放进 ops/${dir} 的文件不进版本库" git -C "${REPO_DIR}" check-ignore -q "ops/${dir}/mine.json"
done

rules_in_container() {
  # rules_in_container <服务> <python 表达式>：按解析结果里的环境变量与挂载，换算出容器里会读到的那份文件，
  # 再交给该服务真实的配置与规则加载器；r 是加载出来的规则。加载失败则失败。
  "${P4_PYTHON}" - "${CONFIG}" "$1" "$2" <<'PY'
import importlib
import json
import os
import sys
from pathlib import Path

service = sys.argv[2]
with open(sys.argv[1], encoding="utf-8") as fh:
    spec = json.load(fh)["services"][service]
for key in [k for k in os.environ if k.startswith(("NOTIFY_", "MARKET_", "SQUEEZE_", "RELAY_"))]:
    del os.environ[key]
os.environ.update({k: str(v) for k, v in spec["environment"].items() if v is not None})
os.environ.update({"RELAY_INGEST_SECRET": "test-only-" + "0" * 32, "LOG_LEVEL": "CRITICAL"})
path = importlib.import_module(f"{service}.config").load_settings().rules_path
if path is not None:
    host = next(v["source"] for v in spec["volumes"] if v["target"] == "/rules")
    path = Path(host) / path.relative_to("/rules")
r = importlib.import_module(f"{service}.rules").load_rules(path)
sys.exit(0 if eval(sys.argv[3]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

change_rules() {
  # change_rules <包内的规则文件> <新文件> <atr_period 的新取值>
  python3 - "$1" "$2" "$3" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    rules = json.load(fh)
rules["kpi"]["atr_period"] = int(sys.argv[3])
rules["rule_version"] = "my-rules"
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    json.dump(rules, fh)
PY
}

if [ "${have_python}" -eq 1 ]; then
  readonly SHIPPED="${REPO_DIR}/services/market/src/market/rules/v1.json"
  render "${TEMPLATE}"
  check "不配时用镜像自带的规则" rules_in_container market "r.rule_version != 'my-rules' and r.kpi.atr_period == 14"
  change_rules "${SHIPPED}" "${DEPLOY}/rules/market.json" 21
  with_lines MARKET_RULES_PATH=/rules/market.json
  check "放一份改过的规则、写一行路径就用上了" \
    rules_in_container market "(r.rule_version, r.kpi.atr_period) == ('my-rules', 21)"
  cp "${CONFIG}" "${WORK}/before-change.json"
  change_rules "${SHIPPED}" "${DEPLOY}/rules/market.json" 34
  check "之后只改文件，重新加载就是新的取值" rules_in_container market "r.kpi.atr_period == 34"
  render "${DEPLOY}/.env"
  check "compose 的解析结果没有变，不需要重建容器" cmp -s "${CONFIG}" "${WORK}/before-change.json"
  printf '{"rule_version": "broken"}' >"${DEPLOY}/rules/market.json"
  check_not "内容不合规时拒绝启动，不会悄悄退回自带的规则" rules_in_container market "True"
  rm -f "${DEPLOY}/rules/market.json"
  check_not "文件不在时同样拒绝启动" rules_in_container market "True"
  cp "${REPO_DIR}/services/squeeze/src/squeeze/rules/v0_1.json" "${DEPLOY}/rules/squeeze.json"
  with_lines SQUEEZE_RULES_PATH=/rules/squeeze.json
  check "妖币雷达同样能换规则文件" rules_in_container squeeze "r is not None"
fi

# ---------------------------------------------------------------- 备份的附加项
check "打开后能解析" with_lines BACKUP_MARKET_RAW=1 BACKUP_NETWORK_MODE=bridge BACKUP_AFTER_TIMEOUT_S=60 \
  "BACKUP_AFTER_COMMAND='/hooks/sync.sh \"\$BACKUP_RESULT_DIR\"'"
check "备份任务知道原始快照归档库在哪里，与 market 写的是同一个文件" \
  expr_ok "e('backup')['BACKUP_MARKET_RAW'] == '1' and mounts('backup')['/data/market']['source'] == mounts('market')['/data']['source'] and e('backup')['MARKET_RAW_DB_PATH'] == e('market')['MARKET_RAW_ARCHIVE_DB_URL'].replace('sqlite:////data/', '/data/market/')"
check "收尾命令里的变量留到容器里才展开" \
  expr_ok "e('backup')['BACKUP_AFTER_COMMAND'].replace('\$\$', '\$') == '/hooks/sync.sh \"\$BACKUP_RESULT_DIR\"' and e('backup')['BACKUP_AFTER_TIMEOUT_S'] == '60'"
check "收尾命令的程序目录只读挂进去，需要时能联网" \
  expr_ok "mounts('backup')['/hooks']['read_only'] is True and s['backup']['network_mode'] == 'bridge'"

finish
