#!/usr/bin/env bash
# 部署约束的黑盒测试：这些都是「在开发机上起一次看不出来、到了服务器上才会出事」的点。
# 只用 `docker compose config` 解析，不需要 Docker 守护进程；没有 docker 命令行时跳过。
# 用法：bash ops/tests/test_deploy.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/deploy-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly COMPOSE="${OPS_DIR}/compose.yml"
readonly TEMPLATE="${OPS_DIR}/.env.example"
readonly CADDYFILE="${OPS_DIR}/Caddyfile"
readonly WEB_DOCKERFILE="${OPS_DIR}/docker/Dockerfile.web"
readonly PY_DOCKERFILE="${OPS_DIR}/docker/Dockerfile.python"
readonly EDGE_VARS="API_MAX_BODY API_RESPONSE_TIMEOUT CDN_CLIENT_IP_HEADER CDN_TRUSTED_RANGES SSE_READ_TIMEOUT UPSTREAM_DIAL_TIMEOUT"

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  printf '跳过：没有 docker compose 命令行\n'
  exit 0
fi

# compose 解析时进程环境优先于 --env-file：先清掉本机导出的同名变量。
for name in ${EDGE_VARS} EDGE_ENABLE_IPV6 SQUEEZE_STOP_GRACE_PERIOD RELAY_CODE_PEPPER; do unset "${name}"; done

render() {
  # render <env 文件>
  docker compose -f "${COMPOSE}" --env-file "$1" --profile tools config --format json >"${WORK}/config.json"
}

expr_ok() {
  # expr_ok <python 表达式>：c 是解析后的 compose，s 是 services；表达式为真则成功。
  python3 - "${WORK}/config.json" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    c = json.load(fh)
s = c["services"]
py = [n for n, svc in s.items() if svc["image"].startswith("crypto-desk/python")]
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

check "模板占位值能解析 compose" render "${TEMPLATE}"

# ---------------------------------------------------------------- 镜像
# 同一个标签有多个构建者时，它们会并行导出并互相抢标签，首次启动可能以 already exists 整体失败。
check "每个镜像标签只有一个服务负责构建" \
  expr_ok "sorted(svc['image'].split(':')[0] for svc in s.values() if 'build' in svc) == ['crypto-desk/python', 'crypto-desk/web']"
# 镜像只存在于本机；缺了它就去公共仓库拉同名镜像，等于运行别人发布的东西。
check "所有服务都从不去仓库拉镜像" expr_ok "all(svc.get('pull_policy') == 'never' for svc in s.values())"
check "Python 镜像由中继负责构建（其他常驻服务都依赖它）" expr_ok "'build' in s['relay']"
check "其余常驻的 Python 服务都依赖中继，单独 up 时也会带上构建" \
  expr_ok "all('relay' in s[n]['depends_on'] for n in py if n != 'relay' and not s[n].get('profiles'))"
check "构建后端固定了版本（它在镜像构建时执行，不受 --locked 约束）" \
  grep -Eq '^build-constraint-dependencies = .*"hatchling==[0-9.]+"' "${REPO_DIR}/pyproject.toml"
check "锁文件记着同一条约束" grep -Eq 'build-constraints = .*hatchling' "${REPO_DIR}/uv.lock"

# ---------------------------------------------------------------- 运行时
# 新版 Docker 不再给容器很高的描述符上限，中继的每条实时通道占一个，1024 远不够。
check "Python 服务的描述符上限写死，不依赖宿主机默认值" \
  expr_ok "all(s[n]['ulimits']['nofile'] == {'soft': 65536, 'hard': 65536} for n in py)"
check "描述符上限高于中继允许的实时通道总数" \
  test 65536 -gt "$(grep -A3 'sse_max_subscribers' "${REPO_DIR}/services/relay/src/relay/config.py" | grep -oE '[0-9]{3,}' | head -n 1)"
# 1 号进程收到没装处理函数的信号时，内核直接忽略：刚启动就停，会一直等到宽限期满才被强杀。
check "Python 服务由 init 转发停止信号" expr_ok "all(s[n].get('init') is True for n in py)"
check "妖币雷达有停止宽限期" expr_ok "s['squeeze']['stop_grace_period'] == '20s'"
# 默认只等 10 秒：正在改名换备份时被强杀，会留下换到一半的备份集。
check "备份与恢复有足够的时间收尾" expr_ok "s['backup']['stop_grace_period'] == '2m0s'"
# Docker Desktop 自带这个名字，Linux 上的引擎没有；代理装在宿主机上时容器靠它找到代理。
check "要出网的服务都能解析宿主机名" \
  expr_ok "all(any('host.docker.internal' in h and 'host-gateway' in h for h in s[n].get('extra_hosts') or []) for n in ('squeeze', 'market', 'chain', 'research'))"

# ---------------------------------------------------------------- 公网入口
# compose 不看挂载文件的内容：Caddyfile 挂进去的话，只改它时升级命令不会重建容器。
check "Caddyfile 打进镜像" grep -Eq '^COPY ops/Caddyfile /etc/caddy/Caddyfile$' "${WEB_DOCKERFILE}"
check "Caddyfile 不再用挂载" expr_ok "not [v for v in s['caddy']['volumes'] if v['type'] == 'bind']"
check "构建上下文放行了 Caddyfile" grep -qx '!ops/Caddyfile' "${OPS_DIR}/docker/Dockerfile.web.dockerignore"
check "构建时校验 Caddyfile" grep -Eq 'caddy validate' "${WEB_DOCKERFILE}"

for name in ${EDGE_VARS}; do
  check "反代参数 ${name} 传进 caddy 容器" expr_ok "'${name}' in s['caddy']['environment']"
  check "反代参数 ${name} 在 Caddyfile 里被用到" grep -q "{\$${name}" "${CADDYFILE}"
  check "反代参数 ${name} 写在模板里" grep -Eq "^${name}=" "${TEMPLATE}"
done
cp "${WORK}/config.json" "${WORK}/template.json"
grep -vE "^($(printf '%s' "${EDGE_VARS}" | tr ' ' '|')|EDGE_ENABLE_IPV6)=" "${TEMPLATE}" >"${WORK}/old.env"
check "没有这几行的旧 ops/.env 照样能解析" render "${WORK}/old.env"
check "且结果与新模板相同" cmp -s "${WORK}/config.json" "${WORK}/template.json"

# 静态页与接口的 HSTS 不一致时，浏览器以最后收到的为准，策略会随请求先后来回变。
relay_hsts="\"max-age=$(grep -E '^ *hsts_max_age_s' "${REPO_DIR}/services/relay/src/relay/config.py" | grep -oE '[0-9_]{6,}' | tr -d _)\""
caddy_hsts="$(grep 'Strict-Transport-Security' "${CADDYFILE}" | grep -oE '"max-age=[^"]*"')"
check "静态页与接口的 HSTS 相同（${caddy_hsts}）" test "${relay_hsts}" = "${caddy_hsts}"
check "传给中继的客户端地址由 Caddy 判定，每个转发都写了" \
  test "$(grep -c 'header_up X-Forwarded-For {client_ip}' "${CADDYFILE}")" = "$(grep -c 'reverse_proxy' "${CADDYFILE}")"
check "从右往左认客户端地址，访客伪造的转发头不算数" grep -q 'trusted_proxies_strict' "${CADDYFILE}"

check "默认不开容器网络的 IPv6" expr_ok "not c['networks']['edge'].get('enable_ipv6')"
sed 's/^EDGE_ENABLE_IPV6=.*/EDGE_ENABLE_IPV6=true/' "${TEMPLATE}" >"${WORK}/v6.env"
check "打开 IPv6 后能解析" render "${WORK}/v6.env"
check "只有对外的网络开了 IPv6" \
  expr_ok "[n for n, net in c['networks'].items() if net.get('enable_ipv6')] == ['edge']"

# ---------------------------------------------------------------- 备份与恢复
check "恢复为模板默认的解析结果" render "${TEMPLATE}"
check "备份任务拿得到胡椒（只用来写指纹），研究任务拿不到任何密钥" \
  expr_ok "'RELAY_CODE_PEPPER' in s['backup']['environment'] and not [k for k in s['research']['environment'] if 'SECRET' in k or 'PEPPER' in k or 'TOKEN' in k]"
check "备份任务仍然不联网" expr_ok "s['backup']['network_mode'] == 'none'"
for script in backup.sh restore.sh backup-lib.sh; do
  check "镜像里装了 ${script}" grep -Eq "^COPY --chmod=0755 .*ops/${script}" "${PY_DOCKERFILE}"
  check "构建上下文放行了 ${script}" grep -qx "!ops/${script}" "${OPS_DIR}/docker/Dockerfile.python.dockerignore"
done

finish
