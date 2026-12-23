"""规则版本：写入口每收到一份块就旁路记一次；接口给出当前版本、历史版本与评分的两个版本。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from common.logging import get_logger
from relay.admin.facts import SCORER_ROLES, FactsCache, ScorerFacts
from relay.admin.store import AdminStore, SeenVersion
from relay.blocks import StoredBlock
from relay.db import DatabaseError
from relay.hooks import BlockNotifier

__all__ = ["VersionObserver", "versions_view"]

_log = get_logger(__name__)
_MS: Final = 1000
_SCORE_BLOCK: Final = "score"
_FACTOR_SET_KEY: Final = "factor_set_version"


class _VersionWriter:
    """真正落库的一端，只在自己的后台线程里跑。

    版本没变时不必每分钟写一次：隔 `touch_interval_ms` 才刷新「最近出现」，
    所以已被替换的版本，它的最近出现时刻最多偏早这么久。
    """

    def __init__(self, store: AdminStore, facts: FactsCache, *, touch_interval_ms: int) -> None:
        self._store = store
        self._facts = facts
        self._touch_interval_ms = touch_interval_ms
        self._written: Mapping[str, tuple[tuple[tuple[str, str], ...], int]] = {}

    def on_accepted(self, block: StoredBlock) -> None:
        self.record(block, block.received_ms)

    def record(self, block: StoredBlock, seen_ms: int) -> None:
        versions = self._facts.get(block).versions
        previous = self._written.get(block.name)
        if previous is not None:
            known, written_ms = previous
            if known == versions and seen_ms - written_ms < self._touch_interval_ms:
                return
        try:
            self._store.touch_versions(block.name, versions, seen_ms)
        except DatabaseError as exc:
            _log.error("rule_version_record_failed", block=block.name, error=str(exc))
            return
        if previous is None or previous[0] != versions:
            _log.info("rule_versions_seen", block=block.name, versions=dict(versions))
        self._written = {**self._written, block.name: (versions, seen_ms)}


class VersionObserver:
    """挂到写入口上的观察者：只入队，解析与落库在自己的线程里做，不拖慢其他观察者。

    排队、丢弃计数与异常隔离直接用 `BlockNotifier`，它本来就是干这个的。
    """

    def __init__(self, store: AdminStore, facts: FactsCache, *, touch_interval_s: int) -> None:
        self._writer = _VersionWriter(store, facts, touch_interval_ms=touch_interval_s * _MS)
        self._queue = BlockNotifier((self._writer,))

    def on_accepted(self, block: StoredBlock) -> None:
        self._queue.notify(block)

    def seed(self, blocks: Iterable[StoredBlock]) -> None:
        """启动时把已经在手里的块记一次。从磁盘恢复的块，生成时刻比「收到」时刻更接近事实。"""
        for block in blocks:
            self._writer.record(block, min(block.generated_ms, block.received_ms))

    def wait_idle(self, timeout_s: float) -> bool:
        return self._queue.wait_idle(timeout_s)


def _version_row(
    block: StoredBlock, key: str, version: str, seen: Mapping[tuple[str, str, str], SeenVersion]
) -> dict[str, Any]:
    known = seen.get((block.name, key, version))
    # 正在用的版本：手里这份块就是最新证据，比库里（隔一段时间才写）更准。
    return {
        "key": key,
        "version": version,
        "first_seen_ms": None if known is None else known.first_seen_ms,
        "last_seen_ms": max(block.received_ms, 0 if known is None else known.last_seen_ms),
    }


def _scorer_view(
    scorers: Iterable[ScorerFacts], rows: Iterable[Mapping[str, Any]]
) -> dict[str, dict[str, Any] | None]:
    first_seen = {row["key"]: row["first_seen_ms"] for row in rows}
    found = {
        scorer.role: {
            "scorer_version": scorer.scorer_version,
            "config_hash": scorer.config_hash,
            "status": scorer.status,
            "first_seen_ms": first_seen.get(scorer.role),
        }
        for scorer in scorers
    }
    return {role: found.get(role) for role in SCORER_ROLES}


def versions_view(
    blocks: Iterable[StoredBlock], facts: FactsCache, store: AdminStore, now_ms: int
) -> dict[str, Any]:
    held = tuple(blocks)
    recorded = store.list_versions()
    seen = {(v.block, v.key, v.version): v for v in recorded}
    current = {(b.name, key, version) for b in held for key, version in facts.get(b).versions}
    rows = {
        b.name: [_version_row(b, key, version, seen) for key, version in facts.get(b).versions]
        for b in held
    }
    score = next((b for b in held if b.name == _SCORE_BLOCK), None)
    scorers = () if score is None else facts.get(score).scorers
    factor_set = None if score is None else facts.get(score).version_of(_FACTOR_SET_KEY)
    return {
        "now_ms": now_ms,
        "blocks": [{"block": name, "versions": versions} for name, versions in rows.items()],
        "scorer": {
            _FACTOR_SET_KEY: factor_set,
            **_scorer_view(scorers, rows.get(_SCORE_BLOCK, [])),
        },
        "history": [
            {
                "block": v.block,
                "key": v.key,
                "version": v.version,
                "first_seen_ms": v.first_seen_ms,
                "last_seen_ms": v.last_seen_ms,
            }
            for v in recorded
            if (v.block, v.key, v.version) not in current
        ],
    }
