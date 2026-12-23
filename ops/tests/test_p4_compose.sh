#!/usr/bin/env bash
# ops/compose.yml 里 P4 部分的黑盒测试：管理端口、归档卷、market 的新变量、research 的一次性服务、
# 归档库的可选备份。只用 `docker compose config` 解析，不需要 Docker 守护进程；没有 docker 命令行时跳过。
# 用法：bash ops/tests/test_p4_compose.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/p4-compose-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly COMPOSE="${OPS_DIR}/compose.yml"
readonly TEMPLATE="${OPS_DIR}/.env.example"
readonly DOCKERFILE="${OPS_DIR}/docker/Dockerfile.python"
# 够长、不是占位值，但一眼可辨是假的。
readonly FAKE_TOKEN="test-only-not-a-real-admin-token-0000000000"

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  printf '跳过：没有 docker compose 命令行\n'
  exit 0
fi

# compose 解析时进程环境优先于 --env-file：先清掉本机导出的同类变量。
for name in $(env | grep -oE '^(RELAY|MARKET|RESEARCH|BACKUP|P4)_[A-Z0-9_]+' || true); do
  case "${name}" in P4_PASSED | P4_FAILED | P4_PYTHON) ;; *) unset "${name}" ;; esac
done

render() {
  # render <env 文件> [输出 json]
  docker compose -f "${COMPOSE}" --env-file "$1" --profile tools config --format json >"${2:-${WORK}/config.json}"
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
  # settings_ok <服务> <python 表达式>：把解析出的容器环境原样交给该服务的 Settings 装载。
  # st 是装载结果，d 是只给必填项时的结果（代码里的默认值）。值为 null 的变量在容器里不存在，照样跳过。
  "${P4_PYTHON}" - "${WORK}/config.json" "$1" "$2" <<'PY'
import importlib
import json
import os
import sys

service = sys.argv[2]
with open(sys.argv[1], encoding="utf-8") as fh:
    container_env = json.load(fh)["services"][service]["environment"]
for key in [k for k in os.environ if k.startswith(("NOTIFY_", "MARKET_", "RELAY_", "RESEARCH_"))]:
    del os.environ[key]
fake = "test-only-" + "0" * 32
required = {"RELAY_INGEST_SECRET": fake, "RELAY_CODE_PEPPER": fake + "1", "LOG_LEVEL": "CRITICAL"}
load = importlib.import_module(f"{service}.config").load_settings
os.environ.update(required)
d = load()
os.environ.update({k: str(v) for k, v in container_env.items() if v is not None})
os.environ.update(required)
st = load()
same = lambda *names: all(getattr(st, n) == getattr(d, n) for n in names)  # noqa: E731
sys.exit(0 if eval(sys.argv[3]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

config_vars() {
  # config_vars <服务> <变量名正则>：该服务的配置真正读取的环境变量名，排序去重后空格相连。
  "${P4_PYTHON}" - "$1" "$2" <<'PY'
import importlib
import re
import sys

cls = importlib.import_module(f"{sys.argv[1]}.config").Settings
prefix = cls.model_config.get("env_prefix") or ""
names = {str(f.validation_alias or prefix + n).upper() for n, f in cls.model_fields.items()}
print(" ".join(sorted(n for n in names if re.fullmatch(sys.argv[2], n))))
PY
}

service_vars() {
  # service_vars <服务> <变量名正则>：compose 传给该容器的变量名，写法同上。
  python3 - "${WORK}/config.json" "$1" "$2" <<'PY'
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    env = json.load(fh)["services"][sys.argv[2]]["environment"]
print(" ".join(sorted(n for n in env if re.fullmatch(sys.argv[3], n))))
PY
}

have_python=1
if [ ! -x "${P4_PYTHON}" ]; then
  have_python=0
  printf '跳过：没有 %s，未做服务配置的装载检查\n' "${P4_PYTHON}"
fi

check "模板占位值能解析 compose" render "${TEMPLATE}"

# ---------------------------------------------------------------- 管理后台
renv="s['relay']['environment']"
check "没设口令时容器里不存在 RELAY_ADMIN_TOKEN（空串会让中继拒绝启动）" \
  expr_ok "'RELAY_ADMIN_TOKEN' in ${renv} and ${renv}['RELAY_ADMIN_TOKEN'] is None"
check "管理应用在容器里监听网卡，端口 8082" \
  expr_ok "(${renv}['RELAY_ADMIN_HOST'], ${renv}['RELAY_ADMIN_PORT']) == ('0.0.0.0', '8082')"
check "中继只发布管理端口，且只绑宿主机回环地址" \
  expr_ok "[(p.get('host_ip'), p['published'], p['target']) for p in s['relay']['ports']] == [('127.0.0.1', '8082', 8082)]"
check "全部发布端口里，除 caddy 外都绑在回环地址上" \
  expr_ok "all(p.get('host_ip') == '127.0.0.1' for n, svc in s.items() if n != 'caddy' for p in svc.get('ports') or [])"
check "模板默认的来源白名单为空（只接受回环来源，即默认谁也进不来）" \
  expr_ok "${renv}['RELAY_ADMIN_ALLOW_IPS'] == ''"
check "口令只给中继，其他服务拿不到" \
  expr_ok "not [n for n, svc in s.items() if n != 'relay' and 'RELAY_ADMIN_TOKEN' in (svc.get('environment') or {})]"
check "反代不知道管理端口：caddy 的上游只有公开端口" \
  expr_ok "'8082' not in json.dumps(s['caddy']) and s['caddy']['environment']['RELAY_UPSTREAM'] == 'relay:8080'"
check_not "Caddyfile 里没有到管理端口或 /admin 的转发" grep -Eiq '8082|admin/api|/admin' "${OPS_DIR}/Caddyfile"
check "静态产物目录是镜像里的路径" expr_ok "${renv}['RELAY_ADMIN_STATIC_DIR'] == '/srv/admin'"

# ---------------------------------------------------------------- 镜像
check "镜像有独立的后台构建阶段" grep -Eq '^FROM node:.* AS admin-web$' "${DOCKERFILE}"
check "构建阶段用后台自己的构建配置" grep -q 'vite build --config admin/vite.config.ts' "${DOCKERFILE}"
check "产物拷到 RELAY_ADMIN_STATIC_DIR 指的目录" \
  grep -Eq '^COPY --from=admin-web .*/web/dist-admin /srv/admin$' "${DOCKERFILE}"
check "新数据目录在镜像里建好并归 app 用户" grep -Eq 'install -d -o app -g app .*/archive .*/exchange' "${DOCKERFILE}"
check "Node 与 pnpm 版本和前端镜像一致" bash -c '
  set -euo pipefail
  test -n "$(grep -E "^ARG (NODE|PNPM)_VERSION=" "$1")"
  test "$(grep -E "^ARG (NODE|PNPM)_VERSION=" "$1")" = "$(grep -E "^ARG (NODE|PNPM)_VERSION=" "$2")"
' _ "${DOCKERFILE}" "${OPS_DIR}/docker/Dockerfile.web"
check "构建上下文放行了前端源码" grep -qx '!web' "${DOCKERFILE}.dockerignore"
check "放行之后又排除了依赖与产物" bash -c '
  set -euo pipefail
  for line in "**/node_modules" "web/dist" "web/dist-admin"; do grep -qxF "${line}" "$1"; done
' _ "${DOCKERFILE}.dockerignore"
check "放行排在密钥文件的排除规则之前（后写的规则优先，否则会把 web/.env 带进去）" bash -c '
  set -euo pipefail
  test "$(grep -nxF "!web" "$1" | cut -d: -f1)" -lt "$(grep -nxF "**/.env" "$1" | cut -d: -f1)"
' _ "${DOCKERFILE}.dockerignore"
check_not "公网静态目录（web 镜像）里没有后台产物" grep -q 'dist-admin' "${OPS_DIR}/docker/Dockerfile.web"

# ---------------------------------------------------------------- 归档
check "归档库在自己的卷里，与登录库分开" \
  expr_ok "{v['target']: v['source'] for v in s['relay']['volumes']} == {'/data': 'relay_data', '/archive': 'relay_archive'} and ${renv}['RELAY_ARCHIVE_DB_URL'] == 'sqlite:////archive/relay_archive.db'"
check "声明了 relay_archive 卷" expr_ok "'relay_archive' in c['volumes']"
check "停机宽限盖得住中继自己的收尾上限（3 + 5 + 5 + 10 秒）" expr_ok "s['relay']['stop_grace_period'] == '30s'"
check "大块限频默认就位" expr_ok "${renv}['RELAY_ARCHIVE_STEP_OVERRIDES'] == 'panorama=300'"

# ---------------------------------------------------------------- market
menv="s['market']['environment']"
check "宏观来源默认四个，不含需要联系方式的那个" \
  expr_ok "${menv}['MARKET_MACRO_SOURCES'] == 'qqq,bitview,bea,fed'"
check "联系方式默认为空，仓库里不带任何取值" expr_ok "${menv}['MARKET_HTTP_CONTACT'] == ''"
check "与 research 共用交换卷" \
  expr_ok "all('p4_exchange' in [v['source'] for v in s[n]['volumes'] if v['target'] == '/exchange'] for n in ('market', 'research'))"

# ---------------------------------------------------------------- research：一次性任务
check "research 在不默认启动的 profile 里" expr_ok "s['research']['profiles'] == ['tools']"
docker compose -f "${COMPOSE}" --env-file "${TEMPLATE}" config --services >"${WORK}/default-services" 2>/dev/null || true
check "默认启动的服务里没有 research 与 backup" bash -c '
  set -euo pipefail; grep -qx relay "$1"; ! grep -qxE "research|backup" "$1"' _ "${WORK}/default-services"
check "跑完即退，不自动重启" expr_ok "s['research']['restart'] == 'no'"
check "不带参数时只看进度，不发任何请求" \
  expr_ok "s['research']['command'] == ['python', '-m', 'research', 'status']"
check "与中继、market 用同一个镜像" expr_ok "s['research']['image'] == s['relay']['image'] == s['market']['image']"
check "只在出站网络上，碰不到写入口" expr_ok "set(s['research']['networks']) == {'egress'}"
check "没有端口、不依赖其他服务" expr_ok "not s['research'].get('ports') and not s['research'].get('depends_on')"
check "拿不到任何密钥" \
  expr_ok "not [k for k in s['research']['environment'] if k.startswith(('RELAY_', 'NOTIFY_')) or 'SECRET' in k or 'TOKEN' in k]"
check "研究库与产物都在自己的卷里" \
  expr_ok "[v['source'] for v in s['research']['volumes'] if v['target'] == '/data'] == ['research_data'] and s['research']['environment']['RESEARCH_DB_URL'] == 'sqlite:////data/research.db' and s['research']['environment']['RESEARCH_DATA_DIR'] == '/data/research'"
check "够不着行情库与中继库" \
  expr_ok "not {v['source'] for v in s['research']['volumes']} & {'market_data', 'relay_data', 'relay_archive'}"
check "容器加固与其他服务相同" \
  expr_ok "s['research']['read_only'] is True and s['research']['cap_drop'] == ['ALL'] and 'no-new-privileges:true' in s['research']['security_opt']"
check "沿用镜像的 /healthz 探活没有意义，已关掉" expr_ok "s['research']['healthcheck'].get('disable') is True"
check "声明了 research_data 与 p4_exchange 卷" expr_ok "{'research_data', 'p4_exchange'} <= set(c['volumes'])"

# ---------------------------------------------------------------- 归档库的可选备份
benv="s['backup']['environment']"
check "归档库默认不备份" expr_ok "${benv}['BACKUP_ARCHIVE'] == '0'"
check "备份任务知道归档库在哪里，且挂了那个卷" \
  expr_ok "[v['target'] for v in s['backup']['volumes'] if v['source'] == 'relay_archive'] == ['/data/archive'] and ${benv}['RELAY_ARCHIVE_DB_PATH'] == '/data/archive/relay_archive.db'"
check "研究库可重建，不进备份" \
  expr_ok "not {v['source'] for v in s['backup']['volumes']} & {'research_data', 'p4_exchange'}"

# ---------------------------------------------------------------- 变量不漂移
readonly RELAY_VARS='RELAY_(ADMIN|ARCHIVE|HISTORY)_[A-Z0-9_]+'
readonly MARKET_VARS='MARKET_(P4_[A-Z0-9_]+|SCORER_[A-Z]+|LSRATIO_INTERVAL_S|CALENDAR_INTERVAL_S|MACRO_SOURCES|HTTP_CONTACT)'
readonly RESEARCH_VARS='RESEARCH_[A-Z0-9_]+'
if [ "${have_python}" -eq 1 ]; then
  check "中继的后台 / 归档 / 回放变量一个不漏地传进容器" \
    same "$(service_vars relay "${RELAY_VARS}")" "$(config_vars relay "${RELAY_VARS}")"
  check "market 的 P4 变量一个不漏地传进容器" \
    same "$(service_vars market "${MARKET_VARS}")" "$(config_vars market "${MARKET_VARS}")"
  check "research 的变量一个不漏地传进容器" \
    same "$(service_vars research "${RESEARCH_VARS}")" "$(config_vars research "${RESEARCH_VARS}")"
  check "compose 的缺省值与中继代码里的默认值一致" \
    settings_ok relay "same('admin_token', 'admin_port', 'admin_session_ttl_s', 'admin_allow_ips', 'archive_enabled', 'archive_blocks', 'archive_step_overrides', 'archive_max_body_bytes', 'archive_full_days', 'archive_mid_days', 'archive_mid_step_s', 'archive_coarse_step_s', 'archive_max_days', 'history_enabled', 'history_max_days', 'history_rate_per_min') and st.admin_token is None"
  check "compose 的缺省值与 market 代码里的默认值一致" \
    settings_ok market "same('p4_enabled', 'scorer_live', 'scorer_shadow', 'p4_rules_dir', 'p4_panel_settle_s', 'lsratio_interval_s', 'calendar_interval_s', 'macro_sources', 'http_contact')"
  check "compose 的缺省值与 research 代码里的默认值一致" \
    settings_ok research "same('from_date', 'symbol', 'http_proxy', 'backfill_rate_share')"
fi

# 模板与 compose 必须是同一批变量；固定写死在 compose 里的四个（监听地址、路径）不进模板。
readonly TEMPLATE_VARS="${RELAY_VARS}|${MARKET_VARS}|${RESEARCH_VARS}|BACKUP_ARCHIVE"
# RELAY_ADMIN_TOKEN 是不带 ${} 的透传写法，单独补上。
compose_names="$({
  grep -oE "\\$\\{(${TEMPLATE_VARS})" "${COMPOSE}" | tr -d '${'
  grep -oE '^ +RELAY_ADMIN_TOKEN:$' "${COMPOSE}" | tr -d ' :'
} | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ $//' || true)"
check "模板与 compose 的 P4 变量集合一致" same "$(assigned_names "${TEMPLATE}" "${TEMPLATE_VARS}")" "${compose_names}"

# ---------------------------------------------------------------- 旧 ops/.env 与覆盖
cp "${WORK}/config.json" "${WORK}/template.json"
grep -vE "^#? ?(${TEMPLATE_VARS})=" "${TEMPLATE}" >"${WORK}/before-p4.env"
check "升级前的 ops/.env（没有任何 P4 变量）照样能解析" render "${WORK}/before-p4.env"
check "解析结果与新模板逐字节相同" cmp -s "${WORK}/config.json" "${WORK}/template.json"

{
  cat "${WORK}/before-p4.env"
  cat <<ENV
RELAY_ADMIN_TOKEN=${FAKE_TOKEN}
RELAY_ADMIN_ALLOW_IPS=172.30.10.1
RELAY_ADMIN_PUBLISH_PORT=18082
RELAY_ARCHIVE_BLOCKS=market,score
MARKET_MACRO_SOURCES=
MARKET_SCORER_SHADOW=scorer_v1_0
RESEARCH_FROM=2021-06-01
BACKUP_ARCHIVE=1
ENV
} >"${WORK}/p4.env"
check "覆盖后能解析" render "${WORK}/p4.env"
check "口令与来源白名单原样传入" \
  expr_ok "(${renv}['RELAY_ADMIN_TOKEN'], ${renv}['RELAY_ADMIN_ALLOW_IPS']) == ('${FAKE_TOKEN}', '172.30.10.1')"
check "宿主机端口可改，仍只绑回环地址，容器内端口不变" \
  expr_ok "[(p.get('host_ip'), p['published'], p['target']) for p in s['relay']['ports']] == [('127.0.0.1', '18082', 8082)]"
check "宏观来源留空能一路传成空串（全部不启用），不会被缺省值顶掉" expr_ok "${menv}['MARKET_MACRO_SOURCES'] == ''"
check "归档库备份开关可打开" expr_ok "${benv}['BACKUP_ARCHIVE'] == '1'"
if [ "${have_python}" -eq 1 ]; then
  check "中继认得这些取值" \
    settings_ok relay "st.admin_token is not None and st.admin_allow_ips == ('172.30.10.1',) and st.archive_blocks == ('market', 'score')"
  check "market 认得这些取值" settings_ok market "st.macro_sources == () and st.scorer_shadow == 'scorer_v1_0'"
  check "research 认得这些取值" settings_ok research "str(st.from_date) == '2021-06-01'"
fi

finish
