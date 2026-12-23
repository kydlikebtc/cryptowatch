#!/usr/bin/env bash
# ops/seed-p4.py 的测试：平移后的四个块仍符合契约、时刻关系不变、签名与中继的校验一致、失败时退出码非 0。
# 不起中继、不占端口（用 httpx 的内存传输）。需要仓库根的 .venv，没有则跳过。
# 用法：bash ops/tests/test_seed_p4.sh
set -euo pipefail

# shellcheck source=ops/tests/p4_lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/p4_lib.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/seed-p4-test.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT
readonly SEED_PY="${OPS_DIR}/seed-p4.py"
readonly FIXTURES="${REPO_DIR}/tests/fixtures/contract"

if [ ! -x "${P4_PYTHON}" ]; then
  printf '跳过：没有 %s\n' "${P4_PYTHON}"
  exit 0
fi

cat >"${WORK}/cases.py" <<'PY'
"""逐个用例执行：python cases.py <脚本路径> <夹具目录> <用例名>；断言失败即非 0 退出。"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import httpx

from common.clock import FixedClock
from common.signing import verify
from contract import parse_envelope
from publish import PublishConfig, Publisher

SCRIPT, FIXTURES, CASE = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
spec = importlib.util.spec_from_file_location("seed_p4", SCRIPT)
seed = importlib.util.module_from_spec(spec)
sys.modules["seed_p4"] = seed
spec.loader.exec_module(seed)

HOUR = 3_600_000
NOW = 1_800_000_000_000 + 37 * 60_000 + 123  # 不在整点上，平移的取整才测得出来
SECRET = "test-only-" + "0" * 32


def raw(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def moments(value, path=""):
    """（路径, 毫秒）；键名以 _ms 结尾或就叫 ms 的整数。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if (key == "ms" or key.endswith("_ms")) and isinstance(item, int):
                yield f"{path}.{key}", item
            else:
                yield from moments(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from moments(item, f"{path}[{i}]")


def dump(envelope):
    return envelope.model_dump(mode="json", by_alias=True)


def case_blocks():
    names = [e.block for e in seed.load_envelopes(FIXTURES)]
    assert names == ["score", "sentinel_stats", "pivots", "macro"], names


def case_uses_the_populated_samples():
    # 主夹具里的 pivots / macro 是「未接入」形态；这里要灌的是内容齐全的那份。
    by_name = {e.block: e for e in seed.load_envelopes(FIXTURES)}
    assert dump(by_name["pivots"])["payload"]["suspected"]["available"] is True
    assert dump(by_name["macro"])["payload"]["events"]


def case_contract():
    for envelope in seed.restamp_all(seed.load_envelopes(FIXTURES), NOW):
        assert envelope.generated_ms == NOW
        parse_envelope(envelope.block, envelope.model_dump_json(by_alias=True))


def case_shift():
    before = {e.block: dump(e) for e in seed.load_envelopes(FIXTURES)}
    for envelope in seed.restamp_all(seed.load_envelopes(FIXTURES), NOW):
        old = dict(moments(before[envelope.block]["payload"]))
        new = dict(moments(dump(envelope)["payload"]))
        assert old.keys() == new.keys()
        deltas = {new[k] - old[k] for k in old}
        assert len(deltas) <= 1, (envelope.block, deltas)  # 整块一起平移，相对关系不变
        for delta in deltas:
            assert delta % (4 * HOUR) == 0  # 正式格仍落在 UTC 0/4/8/… 点
            assert 0 <= NOW - before[envelope.block]["generated_ms"] - delta < 4 * HOUR


def case_other_values_untouched():
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if not (k == "ms" or k.endswith("_ms"))}
        return [strip(v) for v in value] if isinstance(value, list) else value

    before = {e.block: dump(e)["payload"] for e in seed.load_envelopes(FIXTURES)}
    for envelope in seed.restamp_all(seed.load_envelopes(FIXTURES), NOW):
        assert strip(before[envelope.block]) == strip(dump(envelope)["payload"])


def _publish(status):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json={"ok": status == 200})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            cfg = PublishConfig(
                base_url="http://relay.invalid", secret=SECRET, retries=0, backoff_s=0
            )
            return await seed.seed(FIXTURES, Publisher(client, cfg, FixedClock(NOW)), FixedClock(NOW))

    return asyncio.run(run()), seen


def case_signature():
    ok, seen = _publish(200)
    assert ok is True
    assert [r.url.path.rsplit("/", 1)[1] for r in seen] == [
        "score", "sentinel_stats", "pivots", "macro",
    ]  # fmt: skip
    for request in seen:
        block = request.url.path.rsplit("/", 1)[1]
        ts_s = int(request.headers["X-Timestamp"])
        signature = request.headers["X-Signature"]
        assert verify(SECRET, ts_s, block, request.content, signature, NOW // 1000, 60)
        parse_envelope(block, request.content)


def case_rejected():
    ok, seen = _publish(422)
    assert ok is False
    assert len(seen) == 4  # 一块被拒不影响其余的


def case_missing():
    try:
        seed.load_envelopes(FIXTURES / "no-such-dir")
    except seed.SeedError as exc:
        assert "score" in str(exc)
    else:
        raise AssertionError("夹具不存在时应当报错")


globals()[f"case_{CASE}"]()
PY

run_case() { "${P4_PYTHON}" "${WORK}/cases.py" "${SEED_PY}" "${FIXTURES}" "$1"; }

run_cli() {
  # run_cli <期望退出码> [参数…]：在干净环境里执行脚本，写入口指向一个必然连不上的地址。
  local want="$1" rc=0
  shift
  env -i PATH="${PATH}" RELAY_INGEST_URL="http://127.0.0.1:9" \
    RELAY_INGEST_SECRET="test-only-00000000000000000000000000000000" \
    MARKET_PUBLISH_RETRIES=0 "${P4_PYTHON}" "${SEED_PY}" "$@" >"${WORK}/out" 2>&1 || rc=$?
  test "${rc}" -eq "${want}"
}

check "灌的是两个新块与两个升级后的块" run_case blocks
check "拐点与宏观用的是内容齐全的那份样例" run_case uses_the_populated_samples
check "平移后仍符合契约，内容哈希重算过" run_case contract
check "所有时刻一起按 4 小时的整数倍平移，不落到未来" run_case shift
check "时刻之外的内容一字不变" run_case other_values_untouched
check "签名能通过中继的校验，请求体符合契约" run_case signature
check "被中继拒绝时报失败，其余块照发" run_case rejected
check "夹具缺失时指出是哪个块" run_case missing
check "夹具目录不存在：退出码 1" run_cli 1 --fixtures "${WORK}/nowhere"
check "中继连不上：退出码 1" run_cli 1 --fixtures "${FIXTURES}"
check "日志是一行一个 JSON" sh -c "test -s '${WORK}/out' && ! grep -v '^{.*}\$' '${WORK}/out' | grep -q ."
check_not "日志里没有写入密钥" grep -q 'test-only-0000' "${WORK}/out"
check "参数写错：退出码 2" run_cli 2 --no-such-option

finish
