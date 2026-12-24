#!/usr/bin/env bash
# 妖币雷达运维部分（P5）的黑盒测试：compose 里的探活、镜像里的探活脚本、环境变量模板、make squeeze-run。
# 只用 `docker compose config` 解析，不需要 Docker 守护进程；没有 docker 命令行时只跳过 compose 那几项。
# make 那几项用只记录参数的假 uv，不会真的启动雷达、不访问外网。
# 用法：bash ops/tests/test_squeeze_ops.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/squeeze-ops-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly TEMPLATE="${OPS_DIR}/.env.example"
readonly DEV_TEMPLATE="${OPS_DIR}/dev.env.example"
readonly PROBE="/usr/local/bin/squeeze-healthcheck.py"

# compose 解析时进程环境优先于 --env-file：先清掉本机导出的同类变量。
for name in $(env | grep -oE '^(SQUEEZE|RELAY)_[A-Z0-9_]+' || true); do unset "${name}"; done

# ---------------------------------------------------------------- compose
render() {
  # render <env 文件>
  docker compose -f "${OPS_DIR}/compose.yml" --env-file "$1" config --format json >"${WORK}/config.json"
}

expr_ok() {
  # expr_ok <python 表达式>：s 是 squeeze 服务，e 是它的环境变量；表达式为真则成功。
  python3 - "${WORK}/config.json" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    s = json.load(fh)["services"]["squeeze"]
e = s["environment"]
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

settings_ok() {
  # settings_ok <python 表达式>：把解析出的容器环境原样交给雷达的配置装载，st 是装载结果。
  "${P4_PYTHON}" - "${WORK}/config.json" "$1" <<'PY'
import json
import os
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    container_env = json.load(fh)["services"]["squeeze"]["environment"]
os.environ.update({k: "" if v is None else str(v) for k, v in container_env.items()})
os.environ["RELAY_INGEST_SECRET"] = "test-only-" + "0" * 32

from squeeze.config import Settings  # noqa: E402 - 必须在环境变量就绪之后导入

st = Settings()
sys.exit(0 if eval(sys.argv[2]) else 1)  # noqa: S307 - 表达式全部来自本测试文件
PY
}

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  check "模板占位值能解析 compose" render "${TEMPLATE}"
  check "健康检查启用且调用自己的探活脚本" \
    expr_ok "not s['healthcheck'].get('disable') and s['healthcheck']['test'] == ['CMD', 'python', '${PROBE}']"
  check "探活脚本看的是雷达自己写的状态文件，且落在数据卷里" \
    expr_ok "e['SQUEEZE_HEALTH_STATUS_PATH'] == e['SQUEEZE_STATUS_PATH'] == '/data/squeeze.status.json'"
  check "探活阈值默认 1800 秒，不小于扫描间隔的 3 倍" \
    expr_ok "e['SQUEEZE_HEALTH_MAX_AGE_S'] == '1800' and 1800 >= 3 * int(e['SQUEEZE_INTERVAL_S'])"
  check "首轮要跑几分钟：启动宽限不短于单所扫描预算" expr_ok "s['healthcheck']['start_period'] == '6m0s'"
  check "停止宽限没有变" expr_ok "s['stop_grace_period'] == '20s'"
  if [ -x "${P4_PYTHON}" ]; then
    check "模板默认值能被雷达的配置装载，状态文件路径传得进去" \
      settings_ok "str(st.status_path) == '/data/squeeze.status.json' and st.interval_s == 600"
  else
    printf '跳过：没有 %s，未做服务配置的装载检查\n' "${P4_PYTHON}"
  fi

  # 升级前的 ops/.env 里没有新变量：不能因此起不来。
  grep -v '^SQUEEZE_HEALTH_' "${TEMPLATE}" >"${WORK}/old.env"
  check "没有新变量的旧 ops/.env 照样能解析" render "${WORK}/old.env"
  check "此时探活阈值回落到 1800 秒" expr_ok "e['SQUEEZE_HEALTH_MAX_AGE_S'] == '1800'"
  {
    cat "${WORK}/old.env"
    printf 'SQUEEZE_HEALTH_MAX_AGE_S=5400\n'
  } >"${WORK}/slow.env"
  check "覆盖探活阈值后能解析" render "${WORK}/slow.env"
  check "探活阈值可覆盖" expr_ok "e['SQUEEZE_HEALTH_MAX_AGE_S'] == '5400'"
else
  printf '跳过：没有 docker compose 命令行，未检查 compose\n'
fi

check "镜像里装了雷达的探活脚本" \
  grep -Eq "^COPY --chmod=0755 ops/squeeze-healthcheck\\.py ${PROBE}\$" "${OPS_DIR}/docker/Dockerfile.python"
check "构建上下文放行了雷达的探活脚本" \
  grep -qx '!ops/squeeze-healthcheck.py' "${OPS_DIR}/docker/Dockerfile.python.dockerignore"

# ---------------------------------------------------------------- 环境变量模板
check "生产模板：探活阈值 1800" same "$(value_of "${TEMPLATE}" SQUEEZE_HEALTH_MAX_AGE_S)" 1800
check "生产模板：写明扫描间隔的下限" grep -q '不能低于 472' "${TEMPLATE}"
check "开发模板：写明扫描间隔的下限" grep -q '不能低于 472' "${DEV_TEMPLATE}"
check "生产模板：写明扫描间隔的上限" grep -q '不能超过 1800' "${TEMPLATE}"
check "开发模板：写明扫描间隔的上限" grep -q '不能超过 1800' "${DEV_TEMPLATE}"
check "开发模板：列出状态文件路径" same "$(assigned_names "${DEV_TEMPLATE}" SQUEEZE_STATUS_PATH)" SQUEEZE_STATUS_PATH

shortest_interval() {
  # 用真实的采集器默认限流与内置规则算出最小可用间隔，核对模板里写的数字没有过时。
  "${P4_PYTHON}" - <<'PY'
import math

from common.clock import FixedClock
from squeeze.collectors import CollectorSettings, build_binance_collector, build_okx_collector
from squeeze.rules import load_rules

symbols = load_rules().prefilter.deep_scan_limit
clock, settings = FixedClock(0), CollectorSettings(http_proxy=None)
both = (build_binance_collector(settings, clock=clock), build_okx_collector(settings, clock=clock))
print(math.ceil(max(load.min_s for c in both for load in c.scan_loads(symbols)) / 0.5))
PY
}
if [ -x "${P4_PYTHON}" ]; then
  check "模板里写的下限与采集器算出来的一致" same "$(shortest_interval 2>/dev/null | tail -n 1)" 472
fi

# ---------------------------------------------------------------- make squeeze-run
MAKE_BIN="${MAKE_BIN:-make}"
if command -v "${MAKE_BIN}" >/dev/null 2>&1; then
  cat >"${WORK}/fake-uv" <<'STUB'
#!/usr/bin/env bash
# 假 uv：把收到的参数与关心的环境变量写到 FAKE_UV_LOG，不执行任何东西。
{
  printf 'args=%s\n' "$*"
  printf 'env.SQUEEZE_DB_URL=%s\n' "${SQUEEZE_DB_URL:-}"
} >"${FAKE_UV_LOG}"
STUB
  chmod +x "${WORK}/fake-uv"
  printf 'SQUEEZE_DB_URL=sqlite:///squeeze-ops-test.db\n' >"${WORK}/test.env"
  run_make() {
    env -u MAKEFLAGS -u MFLAGS -u MAKELEVEL -u MAKEOVERRIDES FAKE_UV_LOG="${WORK}/uv.log" \
      "${MAKE_BIN}" -C "${REPO_DIR}" --no-print-directory ENV_FILE="${WORK}/test.env" UV="${WORK}/fake-uv" "$@" \
      >"${WORK}/out" 2>&1
  }
  check "squeeze-run：能执行" run_make squeeze-run
  check "squeeze-run：调用 python -m squeeze run" grep -qx 'args=run python -m squeeze run' "${WORK}/uv.log"
  check "squeeze-run：环境变量文件里的变量导出给了命令" \
    grep -qx 'env.SQUEEZE_DB_URL=sqlite:///squeeze-ops-test.db' "${WORK}/uv.log"
  check "help 能执行" run_make help
  check "help 列出 squeeze-run" grep -q 'squeeze-run  *[^ ]' "${WORK}/out"
  check "能打印 make 的规则库" run_make -pn help
  check "squeeze-run 登记为伪目标" \
    sh -c "grep '^\.PHONY:' '${WORK}/out' | tr ' ' '\n' | grep -qx -- squeeze-run"
  check "test-ops 的空跑能展开" run_make -n test-ops
  for script in test_squeeze_healthcheck.sh test_squeeze_ops.sh; do
    check "test-ops 包含 ${script}" grep -q "bash ops/tests/${script}" "${WORK}/out"
  done
  check "lint-ops 的空跑能展开" run_make -n lint-ops
  for script in test_squeeze_healthcheck.sh test_squeeze_ops.sh; do
    check "lint-ops 对 ${script} 做语法检查" grep -q "bash -n ops/tests/${script}" "${WORK}/out"
  done
  for tool in "ruff check" "ruff format --check" "mypy --strict"; do
    check "lint-ops 对 squeeze-healthcheck.py 跑 ${tool}" grep -q "${tool} ops/squeeze-healthcheck.py" "${WORK}/out"
  done
else
  printf '跳过：没有 %s\n' "${MAKE_BIN}"
fi

finish
