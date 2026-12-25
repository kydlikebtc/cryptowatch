"""从块的信封里抽出后台要看的几样东西：周期、各级规则版本、数据源健康。

块在写入口已经按契约校验过，这里只按字段名取值，不再套模型：别的服务新增的块不用改这里，
只要顶层字段以 `_version` 结尾、数据源健康叫 `data_health` 就能认出来。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from common.logging import get_logger
from relay.blocks import StoredBlock

__all__ = ["BlockFacts", "FactsCache", "ScorerFacts", "extract_facts"]

_log = get_logger(__name__)

SCHEMA_KEY: Final = "schema_version"
SCORER_ROLES: Final = ("live", "shadow")
_SCORE_BLOCK: Final = "score"
_VERSION_SUFFIX: Final = "_version"
# 不在 payload 顶层的版本字段（键就是点分路径）。契约新增了嵌套的版本字段要补在这里，有测试守着。
_NESTED_VERSIONS: Final[Mapping[str, tuple[str, ...]]] = {
    "squeeze": ("rules.rule_version", "run.rule_version"),
    "pivots": ("suspected.rule_version",),
    "score": ("live.factor_set_version", "shadow.factor_set_version"),
}
_SOURCE_KEYS: Final = ("source", "ok", "last_ok_ms", "latency_ms", "error")


@dataclass(frozen=True, slots=True)
class ScorerFacts:
    """score 块里一个评分版本的标识。"""

    role: str  # "live" | "shadow"
    scorer_version: str
    config_hash: str
    status: str

    @property
    def version(self) -> str:
        """落库用的合成标识：同一个版本名改过规则文件也算另一个版本。"""
        return f"{self.scorer_version}@{self.config_hash}"


@dataclass(frozen=True, slots=True)
class BlockFacts:
    cadence_s: int | None
    versions: tuple[tuple[str, str], ...]  # （字段, 版本）；第一个是 schema_version
    sources: tuple[Mapping[str, Any], ...]
    scorers: tuple[ScorerFacts, ...]

    def version_of(self, key: str) -> str | None:
        return dict(self.versions).get(key)


_EMPTY: Final = BlockFacts(cadence_s=None, versions=(), sources=(), scorers=())


def _dig(payload: Mapping[str, Any], path: str) -> object:
    node: object = payload
    for key in path.split("."):
        node = node.get(key) if isinstance(node, Mapping) else None
    return node


def _rule_versions(block: str, payload: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    top = tuple(key for key in payload if key.endswith(_VERSION_SUFFIX))
    found = ((path, _dig(payload, path)) for path in (*top, *_NESTED_VERSIONS.get(block, ())))
    return tuple((path, value) for path, value in found if isinstance(value, str))


def _scorers(block: str, payload: Mapping[str, Any]) -> tuple[ScorerFacts, ...]:
    if block != _SCORE_BLOCK:
        return ()
    views = ((role, payload.get(role)) for role in SCORER_ROLES)
    return tuple(
        ScorerFacts(role, view["scorer_version"], view["config_hash"], view["status"])
        for role, view in views
        if isinstance(view, Mapping)
    )


def _sources(payload: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    rows = payload.get("data_health")
    if not isinstance(rows, list):
        return ()
    return tuple({key: row.get(key) for key in _SOURCE_KEYS} for row in rows)


def extract_facts(block: StoredBlock) -> BlockFacts:
    """解析失败（理论上不会发生）时返回空结果并记日志，不影响其他块。"""
    try:
        envelope = json.loads(block.body)
        payload = envelope["payload"]
        scorers = _scorers(block.name, payload)
        return BlockFacts(
            cadence_s=int(envelope["cadence_s"]),
            versions=(
                (SCHEMA_KEY, str(envelope[SCHEMA_KEY])),
                *_rule_versions(block.name, payload),
                *((scorer.role, scorer.version) for scorer in scorers),
            ),
            sources=_sources(payload),
            scorers=scorers,
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        _log.error(
            "admin_block_unreadable",
            block=block.name,
            generated_ms=block.generated_ms,
            error=f"{type(exc).__name__}: {exc}",
        )
        return _EMPTY


class FactsCache:
    """每个块只留最近一份的抽取结果：大块几百 KB，健康页反复刷新时不必每次重新解析。

    读写都是整体替换字典，不加锁；两个线程同时算同一份时只是白算一次。
    """

    def __init__(self) -> None:
        self._items: Mapping[str, tuple[tuple[str, int], BlockFacts]] = {}

    def get(self, block: StoredBlock) -> BlockFacts:
        stamp = (block.content_hash, block.generated_ms)
        cached = self._items.get(block.name)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        facts = extract_facts(block)
        self._items = {**self._items, block.name: (stamp, facts)}
        return facts
