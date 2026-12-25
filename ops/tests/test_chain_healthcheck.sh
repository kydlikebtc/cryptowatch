#!/usr/bin/env bash
# ops/chain-healthcheck.py 的黑盒测试：只需要 bash 与 python3；仓库根有 .venv 时，
# 另用链上服务自己的写状态文件函数核对一遍，保证两边的字段名没有漂移（没有则跳过）。
# 用法：bash ops/tests/test_chain_healthcheck.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HEALTHCHECK="${SCRIPT_DIR}/../chain-healthcheck.py"
PYTHON="${PYTHON:-python3}"
CHAIN_PYTHON="${CHAIN_PYTHON:-${SCRIPT_DIR}/../../.venv/bin/python}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/chain-health-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT

passed=0
failed=0
ok() {
  passed=$((passed + 1))
  printf 'ok   - %s\n' "$1"
}
fail() {
  failed=$((failed + 1))
  printf 'FAIL - %s\n' "$1"
}
check() {
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then ok "${desc}"; else fail "${desc}"; fi
}

expect_exit() {
  # expect_exit <描述> <期望退出码> <状态文件路径> <阈值秒>；日志落到 ${WORK}/log。
  local desc="$1" want="$2" got=0
  env CHAIN_HEALTH_STATUS_PATH="$3" CHAIN_HEALTH_MAX_AGE_S="$4" \
    "${PYTHON}" "${HEALTHCHECK}" 2>"${WORK}/log" >/dev/null || got=$?
  if [ "${got}" -eq "${want}" ]; then ok "${desc}"; else fail "${desc}（期望 ${want}，实际 ${got}）"; fi
}

write_status() {
  # write_status <路径> <采集成功距今秒|null> <发布成功距今秒|null> [覆盖率] [近一小时权重]：
  # 按链上服务的格式写状态文件；后两项是 JSON 字面量，缺省为 null。
  "${PYTHON}" -c '
import json, sys, time
now_ms = int(time.time() * 1000)
def ago(text):
    return None if text == "null" else now_ms - int(float(text) * 1000)
status = {"cycle_ms": now_ms, "collected_ms": ago(sys.argv[2]), "published_ms": ago(sys.argv[3]),
          "blocks": ["hl_positions"], "coverage_pct": json.loads(sys.argv[4]),
          "hl_weight_1h": json.loads(sys.argv[5])}
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(status))
' "$1" "$2" "$3" "${4:-null}" "${5:-null}"
}

STATUS="${WORK}/chain.status.json"

# ---------------------------------------------------------------- 新鲜
write_status "${STATUS}" 10 10 71.25 41200
expect_exit "刚成功采集并发布过：健康" 0 "${STATUS}" 300
check "健康时日志事件为 health.ok" grep -q '"event":"health.ok"' "${WORK}/log"
check "日志每行都是 JSON 对象" sh -c "! grep -v '^{.*}\$' '${WORK}/log' | grep -q ."
check "日志带服务名" grep -q '"service":"chain-healthcheck"' "${WORK}/log"
check "日志带覆盖率" grep -q '"coverage_pct":71.25' "${WORK}/log"
check "日志带近一小时的 HL 权重" grep -q '"hl_weight_1h":41200' "${WORK}/log"

# 覆盖率与权重只供排障：冷启动普查期覆盖率本来就低，HL 停用时两项都是 null，都不该判成不健康。
write_status "${STATUS}" 10 10 0.4 0
expect_exit "冷启动、覆盖率接近 0：仍算健康" 0 "${STATUS}" 300
write_status "${STATUS}" 10 10 null null
expect_exit "Hyperliquid 停用（覆盖率与权重为 null）：仍算健康" 0 "${STATUS}" 300
check "没有取值时日志写 null" grep -q '"coverage_pct":null' "${WORK}/log"
write_status "${STATUS}" 10 10 '"abc"' true
expect_exit "覆盖率与权重的类型不对：不影响判定" 0 "${STATUS}" 300
check "类型不对的取值按 null 记" grep -q '"coverage_pct":null,"hl_weight_1h":null' "${WORK}/log"

# ---------------------------------------------------------------- 内存与发布次数
# 只供排障，不参与判定；旧版服务写的文件里没有这几项，新脚本照样能用。
check "旧版状态文件没有这几项：日志写 null" \
  grep -q '"rss_mb":null,"rss_peak_mb":null,"publish_ok_1h":null,"publish_retry_1h":null,"publish_gave_up_1h":null' "${WORK}/log"
write_vitals() {
  # write_vitals <路径> <JSON 对象>：在一份新鲜的状态文件上加几项读数。
  write_status "$1" 10 10
  "${PYTHON}" -c '
import json, sys
path = sys.argv[1]
status = {**json.load(open(path, encoding="utf-8")), **json.loads(sys.argv[2])}
open(path, "w", encoding="utf-8").write(json.dumps(status))
' "$1" "$2"
}
write_vitals "${STATUS}" '{"rss_mb":412.5,"rss_peak_mb":530.0,"publish_ok_1h":0,"publish_retry_1h":7,"publish_gave_up_1h":12}'
expect_exit "放弃次数再多、内存再高也不影响判定" 0 "${STATUS}" 300
check "日志带内存占用" grep -q '"rss_mb":412.5,"rss_peak_mb":530.0' "${WORK}/log"
check "日志带近一小时的发布次数" grep -q '"publish_ok_1h":0,"publish_retry_1h":7,"publish_gave_up_1h":12' "${WORK}/log"
write_vitals "${STATUS}" '{"rss_mb":"abc","publish_ok_1h":true,"publish_retry_1h":[1],"以后新增的":{"x":1}}'
expect_exit "读数的类型不对、多出不认识的字段：不影响判定" 0 "${STATUS}" 300
check "类型不对的读数按 null 记" grep -q '"rss_mb":null,"rss_peak_mb":null,"publish_ok_1h":null,"publish_retry_1h":null' "${WORK}/log"

# ---------------------------------------------------------------- 过期
write_status "${STATUS}" 10 1000 71.25 41200
expect_exit "采集正常但发布长时间没成功（密钥配错、中继版本旧）：不健康" 1 "${STATUS}" 300
check "过期时日志事件为 health.stale" grep -q '"event":"health.stale"' "${WORK}/log"
check "过期日志指出是发布" grep -q '"what":"published"' "${WORK}/log"
check "过期日志带阈值" grep -q '"max_age_s":300' "${WORK}/log"
check "过期日志同样带覆盖率" grep -q '"coverage_pct":71.25' "${WORK}/log"
expect_exit "阈值放宽后同一份状态算健康" 0 "${STATUS}" 2000

write_status "${STATUS}" 1000 10
expect_exit "发布正常但采集长时间全部失败（出站网络断开）：不健康" 1 "${STATUS}" 300
check "过期日志指出是采集" grep -q '"what":"collected"' "${WORK}/log"

write_status "${STATUS}" 10 null
expect_exit "从未发布成功过：不健康" 1 "${STATUS}" 300
check "从未成功时日志事件为 health.never" grep -q '"event":"health.never"' "${WORK}/log"

# 库一直在被写（每 5 秒落一次缓冲）不能让探针通过：探针根本不看库。
printf 'x' >"${WORK}/chain.db"
write_status "${STATUS}" 1000 1000
expect_exit "库文件刚写过但采集与发布都停了：不健康" 1 "${STATUS}" 300

# ---------------------------------------------------------------- 缺失、损坏与配置错误
expect_exit "状态文件不存在：不健康" 1 "${WORK}/nope.json" 300
check "缺文件时日志事件为 health.status_missing" grep -q '"event":"health.status_missing"' "${WORK}/log"

printf '{not json' >"${WORK}/broken.json"
expect_exit "状态文件不是合法 JSON：不健康" 1 "${WORK}/broken.json" 300
check "损坏时日志事件为 health.status_unreadable" grep -q '"event":"health.status_unreadable"' "${WORK}/log"
printf '[1,2]' >"${WORK}/shape.json"
expect_exit "状态文件不是对象：不健康" 1 "${WORK}/shape.json" 300
printf '{"collected_ms":"abc","published_ms":true}' >"${WORK}/types.json"
expect_exit "时刻字段类型不对：不健康" 1 "${WORK}/types.json" 300

got=0
env -u CHAIN_HEALTH_STATUS_PATH CHAIN_HEALTH_MAX_AGE_S=300 "${PYTHON}" "${HEALTHCHECK}" 2>"${WORK}/log" || got=$?
if [ "${got}" -eq 2 ]; then ok "缺少 CHAIN_HEALTH_STATUS_PATH：配置错误（2）"; else fail "缺少 CHAIN_HEALTH_STATUS_PATH 应返回 2，实际 ${got}"; fi
check "配置错误日志指出变量名" grep -q 'CHAIN_HEALTH_STATUS_PATH' "${WORK}/log"

got=0
env -u CHAIN_HEALTH_MAX_AGE_S CHAIN_HEALTH_STATUS_PATH="${STATUS}" "${PYTHON}" "${HEALTHCHECK}" 2>"${WORK}/log" || got=$?
if [ "${got}" -eq 2 ]; then ok "缺少 CHAIN_HEALTH_MAX_AGE_S：配置错误（2）"; else fail "缺少 CHAIN_HEALTH_MAX_AGE_S 应返回 2，实际 ${got}"; fi

write_status "${STATUS}" 10 10
expect_exit "阈值不是数字：配置错误（2）" 2 "${STATUS}" abc
expect_exit "阈值为 0：配置错误（2）" 2 "${STATUS}" 0
expect_exit "阈值为负数：配置错误（2）" 2 "${STATUS}" -5
expect_exit "阈值为 nan：配置错误（2）" 2 "${STATUS}" nan

# 路径里的引号与反斜杠不能弄坏 JSON。
ODD="${WORK}/od\"d.json"
write_status "${ODD}" 10 10
expect_exit "路径含双引号：照常工作" 0 "${ODD}" 300
check "含双引号的路径在日志里仍是合法 JSON" \
  "${PYTHON}" -c 'import json, sys; [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]' "${WORK}/log"

# ---------------------------------------------------------------- 与服务的写法对得上
if [ -x "${CHAIN_PYTHON}" ]; then
  REAL="${WORK}/real/chain.status.json"
  check "链上服务自己的函数能写出状态文件" "${CHAIN_PYTHON}" -c '
import sys, time
from pathlib import Path
from chain.runtime.status import ChainStatus, write_status
now_ms = int(time.time() * 1000)
status = ChainStatus(cycle_ms=now_ms, collected_ms=now_ms, published_ms=now_ms,
                     blocks=("hl_positions",), coverage_pct=66.5, hl_weight_1h=1234,
                     rss_mb=321.5, rss_peak_mb=400.0, publish_ok_1h=5, publish_retry_1h=2, publish_gave_up_1h=1)
sys.exit(0 if write_status(Path(sys.argv[1]), status) else 1)
' "${REAL}"
  expect_exit "服务写出的状态文件：健康" 0 "${REAL}" 300
  check "读得到服务写的覆盖率与权重" grep -q '"coverage_pct":66.5,"hl_weight_1h":1234' "${WORK}/log"
  check "读得到服务写的内存与发布次数" \
    grep -q '"rss_mb":321.5,"rss_peak_mb":400.0,"publish_ok_1h":5,"publish_retry_1h":2,"publish_gave_up_1h":1' "${WORK}/log"
else
  printf '跳过：没有 %s，未核对服务写出的状态文件\n' "${CHAIN_PYTHON}"
fi

printf '\n通过 %d，失败 %d\n' "${passed}" "${failed}"
test "${failed}" -eq 0
