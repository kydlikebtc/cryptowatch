"""留存每轮的原始数据：全市场价格每轮都存，打分输入按间隔存（P6 规格第 5 节）。

打分输入是全部评过分的合约的 `Facts`（含没上榜的），连同线上当时的分数与阶段：换一份规则重算时有完整
的输入，用同一份规则重算时能核对算得对不对。没入围深扫的合约没有输入，也就无从重算。

留存只为以后的研究服务，写不进去只记日志，不影响这一轮。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from sqlalchemy.exc import SQLAlchemyError

from common.logging import get_logger
from contract import Exchange, SqueezeCandidate, SqueezeRules, StageCode
from squeeze.candidate import Facts
from squeeze.collecting import ExchangeScan
from squeeze.renames import current_sym
from squeeze.storage import ArchiveRepo, RoundPrices, ScoreInputs
from squeeze.storage.archive import pack, unpack

_log = get_logger(__name__)
_FORMAT: Final = 1
_SHARED: Final = "exchange"
"""一份里各合约相同的字段，不逐行存。"""
_FACT_FIELDS: Final = tuple(f.name for f in dataclasses.fields(Facts) if f.name != _SHARED)
_SLACK_MS: Final = 30_000
"""每轮的开始时刻会漂几毫秒到几秒：差一点点不满间隔时照样存，否则会整整晚一个扫描周期。"""


@dataclass(frozen=True, slots=True)
class StoredScore:
    """留存的一个合约：打分输入，与线上当时的分数、阶段。"""

    facts: Facts
    score: int
    stage: StageCode


def encode_inputs(facts: Sequence[Facts], candidates: Sequence[SqueezeCandidate]) -> bytes:
    """按列压缩；两个序列一一对应。

    Raises:
        ValueError: 两个序列对不上，或含无法表示的数（NaN、无穷）。
    """
    if [f.inst_id for f in facts] != [c.inst_id for c in candidates]:
        raise ValueError("打分输入与候选对不上")
    return pack(
        {
            "format": _FORMAT,
            "facts": {name: [getattr(f, name) for f in facts] for name in _FACT_FIELDS},
            "score": [c.squeeze_score for c in candidates],
            "stage": [c.stage_code for c in candidates],
        }
    )


def decode_inputs(stored: ScoreInputs) -> tuple[StoredScore, ...]:
    """还原一份打分输入，顺序同写入时；改过名的代号换成现在用的，其余原样。

    Raises:
        ValueError: 内容损坏，或是认不出的格式。
    """
    content = unpack(stored.payload)
    if content.get("format") != _FORMAT:
        raise ValueError(f"认不出的留存格式: {content.get('format')!r}")
    try:
        columns: dict[str, list[Any]] = content["facts"]
        rows = zip(*(columns[name] for name in _FACT_FIELDS), strict=True)
        raw = [
            Facts(exchange=stored.exchange, **dict(zip(_FACT_FIELDS, row, strict=True)))
            for row in rows
        ]
        facts = [dataclasses.replace(f, sym=current_sym(f.sym)) for f in raw]
        return tuple(
            StoredScore(fact, int(score), cast("StageCode", stage))
            for fact, score, stage in zip(facts, content["score"], content["stage"], strict=True)
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"留存内容缺字段: {type(exc).__name__}") from exc


def inputs_due(last_ms: int | None, now_ms: int, interval_s: int) -> bool:
    """这一轮要不要留存打分输入；`interval_s` 为 0 是关闭。

    最近一份的时刻在将来说明时钟往回调过：照存，否则会一直停到时钟追上来。
    """
    if interval_s <= 0:
        return False
    if last_ms is None or last_ms > now_ms:
        return True
    return now_ms - last_ms >= interval_s * 1000 - _SLACK_MS


def _keep_inputs(
    archive: ArchiveRepo, scan: ExchangeScan, rules: SqueezeRules, now_ms: int, interval_s: int
) -> None:
    if not scan.facts or not inputs_due(archive.last_inputs_ms(scan.exchange), now_ms, interval_s):
        return
    payload = encode_inputs(scan.facts, scan.candidates)
    archive.save_inputs(
        ScoreInputs(scan.exchange, now_ms, rules.rule_version, len(scan.facts), payload)
    )
    _log.info(
        "score_inputs_kept",
        exchange=scan.exchange,
        at_ms=now_ms,
        contracts=len(scan.facts),
        bytes=len(payload),
        rule_version=rules.rule_version,
    )


def _keep_prices(archive: ArchiveRepo, scan: ExchangeScan, now_ms: int) -> None:
    if scan.prices:
        scanned = tuple(f.inst_id for f in scan.facts)
        archive.save_prices(RoundPrices(scan.exchange, now_ms, scan.prices, scanned))


def keep_round(
    archive: ArchiveRepo,
    scans: Sequence[ExchangeScan],
    rules: SqueezeRules,
    *,
    now_ms: int,
    interval_s: int,
) -> tuple[Exchange, ...]:
    """留存一轮，返回没存成的交易所；各所互不影响。"""
    failed: list[Exchange] = []
    for scan in scans:
        try:
            _keep_prices(archive, scan, now_ms)
            _keep_inputs(archive, scan, rules, now_ms, interval_s)
        except (SQLAlchemyError, ValueError):
            _log.exception("round_not_kept", exchange=scan.exchange, at_ms=now_ms)
            failed.append(scan.exchange)
    return tuple(failed)
