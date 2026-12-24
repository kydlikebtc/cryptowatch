"""取数：把中继手上的东西读成一份 `Snapshot`。只读，各项互不牵连。

在运维告警自己的线程里跑。块存储与计数器的读取都不等锁或只等一瞬间，登录库用自己的连接。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, Final

from common.logging import get_logger
from contract import BLOCK_SPECS
from relay.admin.facts import FactsCache
from relay.blocks import StoredBlock
from relay.counters import LoginEvent
from relay.models import LoginResult
from relay.netutil import network_key
from relay.opsalert.backup import read_backup_status
from relay.opsalert.disks import read_disks
from relay.opsalert.model import BlockState, LoginState, Snapshot, SourceReport
from relay.opsalert.publishers import publisher_of
from relay.ratelimit import rate_key
from relay.runtime import Runtime
from relay.sharing import SharingReport, load_sharing_rules, read_sharing
from sentinelkit import EngineCfg

__all__ = ["FactsReader"]

_log = get_logger(__name__)

_S: Final = 1_000
_MIN: Final = 60 * _S


def _report(row: Mapping[str, Any]) -> SourceReport:
    return SourceReport(
        name=str(row["source"]),
        ok=bool(row["ok"]),
        last_ok_ms=row["last_ok_ms"],
        error=row["error"],
    )


class FactsReader:
    """记着三样跨轮的东西：解析过的块、从未成功过的源第一次失败的时刻、上次查共享的时刻。"""

    def __init__(self, runtime: Runtime, cfg: EngineCfg, *, started_ms: int) -> None:
        """
        Raises:
            ConfigError: 共享判断的规则文件有误。
        """
        self._runtime = runtime
        self._cfg = cfg
        self._started_ms = started_ms
        self._sharing_rules = load_sharing_rules()
        self._blocks = FactsCache()
        self._never_ok: Mapping[tuple[str, str], int] = {}
        self._sharing_ms: int | None = None
        self._broken: frozenset[str] = frozenset()

    def restart(self, now_ms: int) -> None:
        """整台机器刚睡醒：块的期限、从未成功过的源失败了多久，都从此刻重新算。"""
        self._started_ms = now_ms
        self._never_ok = {}

    def read(self, *, installed_ms: int) -> Snapshot:
        now_ms, settings = self._runtime.clock.now_ms(), self._runtime.settings
        blocks = self._guard("blocks", self._read_blocks)
        if blocks is not None:
            self._never_ok = self._first_failures(blocks, now_ms)
        return Snapshot(
            now_ms=now_ms,
            started_ms=self._started_ms,
            installed_ms=installed_ms,
            blocks=blocks,
            logins=self._guard("logins", lambda: self._read_logins(now_ms)),
            sharing=self._guard("sharing", lambda: self._read_sharing(now_ms)),
            backup=self._guard(
                "backup", lambda: read_backup_status(settings.ops_backup_status_path)
            ),
            disks=self._guard("disks", lambda: read_disks(settings)),
            never_ok_since=self._never_ok,
        )

    def _guard[T](self, part: str, read: Callable[[], T]) -> T | None:
        """取不到就返回 None（相关规则维持现状）。一直坏着只在第一次记日志，好了再记一条。"""
        try:
            value = read()
        except Exception:
            if part not in self._broken:
                self._broken = self._broken | {part}
                _log.exception("ops_fact_unavailable", part=part)
            return None
        if part in self._broken:
            self._broken = self._broken - {part}
            _log.info("ops_fact_back", part=part)
        return value

    def _read_blocks(self) -> tuple[BlockState, ...]:
        return tuple(self._block(block) for block in self._runtime.blocks.snapshot())

    def _block(self, block: StoredBlock) -> BlockState:
        found = self._blocks.get(block)
        return BlockState(
            name=block.name,
            generated_ms=block.generated_ms,
            cadence_s=found.cadence_s or BLOCK_SPECS[block.name].default_cadence_s,
            sources=tuple(_report(row) for row in found.sources),
        )

    def _first_failures(
        self, blocks: tuple[BlockState, ...], now_ms: int
    ) -> Mapping[tuple[str, str], int]:
        failing = {
            (publisher_of(block.name).key, report.name)
            for block in blocks
            for report in block.sources
            if not report.ok and report.last_ok_ms is None
        }
        return {key: self._never_ok.get(key, now_ms) for key in failing}

    def _read_logins(self, now_ms: int) -> LoginState:
        def count(event: LoginEvent, rule_id: str) -> int:
            minutes = int(self._cfg.rule(rule_id).param("window_min"))
            return self._runtime.login_stats.count(event, now_ms, minutes=minutes)

        window_ms = self._cfg.rule("ops_login_bruteforce").param("window_min") * _MIN
        with self._runtime.db.read() as repo:
            failed = repo.failed_logins(now_ms - int(window_ms))
        networks: Counter[str] = Counter()
        for item in failed:
            networks[network_key(item.ip)] += item.count
        limited = {rate_key(f.ip) for f in failed if f.result is LoginResult.RATE_LIMITED}
        return LoginState(
            global_limited=count(LoginEvent.RATE_LIMITED_GLOBAL, "ops_login_global_limited"),
            reserved_limited=count(LoginEvent.RATE_LIMITED_RESERVED, "ops_login_global_limited"),
            invalid_codes=sum(f.count for f in failed if f.result is LoginResult.INVALID_CODE),
            limited_sources=len(limited),
            networks=tuple(sorted(networks.items(), key=lambda item: (-item[1], item[0]))),
            ip_lost=count(LoginEvent.CLIENT_IP_LOST, "ops_client_ip_lost"),
            admin_invalid=count(LoginEvent.ADMIN_INVALID_TOKEN, "ops_admin_login_failed"),
            admin_limited=count(LoginEvent.ADMIN_RATE_LIMITED, "ops_admin_login_failed"),
        )

    def _read_sharing(self, now_ms: int) -> tuple[SharingReport, ...] | None:
        """要读一整天的登录记录，不必每轮都查；没到时候返回 None，维持现状。"""
        every_ms = self._cfg.rule("ops_code_sharing").param("every_s") * _S
        if self._sharing_ms is not None and now_ms - self._sharing_ms < every_ms:
            return None
        with self._runtime.db.read() as repo:
            reports = read_sharing(repo, now_ms=now_ms, rules=self._sharing_rules)
        self._sharing_ms = now_ms
        return reports
