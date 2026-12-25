"""上一轮快照的精简版：每轮落库，重启后接着和它比（P6 规格 4.3）。

变化型的规则要拿本轮和上一轮比。上一轮原来只在内存里，重启后的第一轮因此只能当基线，停机前后那几分钟
发生的变化就永远没有事件。这里把规则用得到的部分存进 `calc_states`；停机不超过规定的时长时当作
上一轮，更久、时钟倒退、规则换了版本或内容读不懂时照旧只作基线。

各类数据回来的时刻不同：HL 块第一轮就有，两个慢块要等几分钟。所以按数据种类各自等：某类数据重启后
**第一次出现**的那一轮，才拿停机前的那一份和它比；还没等到就又重启，停机前的那一份继续留着。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from typing import Final

from chain.ports import OpsStore
from chain.runtime import states
from chain.sentinel import CHAIN_DATA_KINDS, BigTradeWindow, ChainDataKind, ChainSnapshot
from common.logging import get_logger
from contract import CexPositionsBlock, HlPositionsBlock, LiqEstBlock

__all__ = [
    "ResumePoint",
    "SavedBlock",
    "SavedRound",
    "load_resume",
    "pack_round",
    "resume_from",
    "save_round",
]

_log = get_logger(__name__)
_NO_WINDOW: Final = BigTradeWindow(0, 0, ())
"""大额成交是水位型的规则，不看上一轮的窗口。"""


@dataclass(frozen=True, slots=True)
class SavedBlock:
    """某个块最近一次出现时的样子。

    Attributes:
        round_ms: 那一轮的时刻。
        body: 去掉规则用不到的大字段之后的块，JSON。
    """

    round_ms: int
    body: str


@dataclass(frozen=True, slots=True)
class SavedRound:
    """落库的一轮（`calc_states` 的键 `sentinel.prev`）。其余字段同 `ChainSnapshot`。

    Attributes:
        magnet_label_rounds: 与 `hl` 同一轮的读数。
    """

    now_ms: int
    hl: SavedBlock | None
    cex: SavedBlock | None
    liq_est: SavedBlock | None
    magnet_label_rounds: int
    coverage_low_since_ms: int | None
    leaderboard_last_ok_ms: int | None
    marketdb_bad_since_ms: int | None
    hl_429_10m: int


@dataclass(frozen=True, slots=True)
class ResumePoint:
    """停机前的最后一轮，以及哪几类数据还没有和它比过。

    Attributes:
        snapshot: 停机前的快照；`now_ms` 由 `before` 按数据种类换成各自的时刻。
        waiting: (数据种类, 停机前最近一次具备它的轮次时刻)，按 `CHAIN_DATA_KINDS` 的顺序。
    """

    snapshot: ChainSnapshot
    waiting: tuple[tuple[ChainDataKind, int], ...]

    def arrived(
        self, kinds: Collection[ChainDataKind], now_ms: int, resume_ms: int
    ) -> Mapping[ChainDataKind, int]:
        """本轮第一次出现、而且停机前那一份还不太旧的数据种类 → 那一份的时刻。"""
        return {
            kind: seen_ms
            for kind, seen_ms in self.waiting
            if kind in kinds and 0 <= now_ms - seen_ms <= resume_ms
        }

    def before(self, seen_ms: int) -> ChainSnapshot:
        """当作上一轮的快照。"""
        return replace(self.snapshot, now_ms=seen_ms)

    def after(
        self, kinds: Collection[ChainDataKind], now_ms: int, resume_ms: int
    ) -> ResumePoint | None:
        """走完一轮之后还要等的；都比过了或都太旧了为 None。"""
        left = tuple(
            (kind, seen_ms)
            for kind, seen_ms in self.waiting
            if kind not in kinds and 0 <= now_ms - seen_ms <= resume_ms
        )
        return ResumePoint(self.snapshot, left) if left else None


# ---------------------------------------------------------------- 精简
def _slim_hl(block: HlPositionsBlock) -> HlPositionsBlock:
    liq_map = block.liq_map
    return block.model_copy(
        update={
            "liq_map": None if liq_map is None else liq_map.model_copy(update={"bins": ()}),
            "quadrants": None,
            "cost_bands": None,
            "smart_events": tuple(
                event.model_copy(update={"recent": (), "d7": None}) for event in block.smart_events
            ),
            "attributions": (),
            "data_health": (),
        }
    )


def _slim_cex(block: CexPositionsBlock) -> CexPositionsBlock:
    return block.model_copy(
        update={
            "tilt": block.tilt.model_copy(update={"notes": ()}),
            "batches": tuple(group.model_copy(update={"lots": None}) for group in block.batches),
            "unavailable": (),
        }
    )


def _slim_liq_est(block: LiqEstBlock) -> LiqEstBlock:
    profiles = tuple(p.model_copy(update={"bins": (), "mmr": ()}) for p in block.profiles)
    return block.model_copy(update={"profiles": profiles, "unavailable": ()})


def pack_round(snapshot: ChainSnapshot, waiting: ResumePoint | None) -> SavedRound:
    """本轮的快照 → 要落库的样子；还没等到的数据种类沿用停机前的那一份，连同它的时刻。"""
    now_ms, held = snapshot.now_ms, dict(waiting.waiting) if waiting is not None else {}

    def slot(kind: ChainDataKind, body: str | None) -> SavedBlock | None:
        if body is None:
            return None
        return SavedBlock(held.get(kind, now_ms), body)

    old = None if waiting is None else waiting.snapshot
    hl = snapshot.hl or (old.hl if old is not None and "hl" in held else None)
    cex = snapshot.cex or (old.cex if old is not None and "cex" in held else None)
    liq_est = snapshot.liq_est or (old.liq_est if old is not None and "liq_est" in held else None)
    rounds = snapshot.magnet_label_rounds
    if old is not None and "hl" in held:
        rounds = old.magnet_label_rounds
    return SavedRound(
        now_ms=now_ms,
        hl=slot("hl", None if hl is None else _slim_hl(hl).model_dump_json()),
        cex=slot("cex", None if cex is None else _slim_cex(cex).model_dump_json()),
        liq_est=slot(
            "liq_est", None if liq_est is None else _slim_liq_est(liq_est).model_dump_json()
        ),
        magnet_label_rounds=rounds,
        coverage_low_since_ms=snapshot.coverage_low_since_ms,
        leaderboard_last_ok_ms=snapshot.leaderboard_last_ok_ms,
        marketdb_bad_since_ms=snapshot.marketdb_bad_since_ms,
        hl_429_10m=snapshot.hl_429_10m,
    )


def _unpack(saved: SavedRound) -> ResumePoint:
    """
    Raises:
        ValueError: 块的内容不符合当前契约（`pydantic.ValidationError` 是它的子类）。
    """
    hl, cex, liq_est = saved.hl, saved.cex, saved.liq_est
    snapshot = ChainSnapshot(
        now_ms=saved.now_ms,
        hl=None if hl is None else HlPositionsBlock.model_validate_json(hl.body),
        cex=None if cex is None else CexPositionsBlock.model_validate_json(cex.body),
        liq_est=None if liq_est is None else LiqEstBlock.model_validate_json(liq_est.body),
        big_trades_window=_NO_WINDOW,
        health=(),
        magnet_label_rounds=saved.magnet_label_rounds,
        coverage_low_since_ms=saved.coverage_low_since_ms,
        leaderboard_last_ok_ms=saved.leaderboard_last_ok_ms,
        marketdb_bad_since_ms=saved.marketdb_bad_since_ms,
        hl_429_10m=saved.hl_429_10m,
    )
    seen: dict[ChainDataKind, int] = {"big_trades": saved.now_ms, "health": saved.now_ms}
    blocks: tuple[tuple[ChainDataKind, SavedBlock | None], ...] = (
        ("hl", hl), ("cex", cex), ("liq_est", liq_est),
    )  # fmt: skip
    seen |= {kind: slot.round_ms for kind, slot in blocks if slot is not None}
    return ResumePoint(snapshot, tuple((k, seen[k]) for k in CHAIN_DATA_KINDS if k in seen))


# ---------------------------------------------------------------- 存取
def save_round(store: OpsStore, saved: SavedRound, *, rule_version: str) -> None:
    """落库，覆盖上一轮的。

    Raises:
        chain.errors.StorageError: 写库失败。
    """
    states.save(
        store, states.KEY_PREV_ROUND, saved, rule_version=rule_version, cursor_ms=saved.now_ms,
        now_ms=saved.now_ms,
    )  # fmt: skip


def resume_from(saved: SavedRound, *, now_ms: int, resume_ms: int) -> ResumePoint | None:
    """停机不超过 `resume_ms`（含）时给出停机前的那一轮；太久、时钟倒退或读不懂为 None。"""
    gap_ms = now_ms - saved.now_ms
    if not 0 <= gap_ms <= resume_ms:
        _log.info(
            "sentinel_resume_none", now_ms=now_ms, reason="停机太久或时钟倒退",
            saved_ms=saved.now_ms, gap_ms=gap_ms, resume_ms=resume_ms,
        )  # fmt: skip
        return None
    try:
        point = _unpack(saved)
    except ValueError as exc:
        _log.warning("sentinel_resume_unreadable", saved_ms=saved.now_ms, detail=str(exc)[:200])
        return None
    _log.info(
        "sentinel_resumed", now_ms=now_ms, saved_ms=saved.now_ms, gap_ms=gap_ms,
        waiting=dict(point.waiting),
    )  # fmt: skip
    return point


def load_resume(
    store: OpsStore, *, now_ms: int, resume_ms: int, rule_version: str
) -> ResumePoint | None:
    """启动后第一轮调一次，读回停机前的那一轮；没有或接不上为 None（只作基线）。

    Raises:
        chain.errors.StorageError: 读库失败。
    """
    saved = states.load_or_none(store, states.KEY_PREV_ROUND, SavedRound, rule_version)
    if saved is None:
        _log.info("sentinel_resume_none", now_ms=now_ms, reason="没有可用的上一轮")
        return None
    return resume_from(saved, now_ms=now_ms, resume_ms=resume_ms)
