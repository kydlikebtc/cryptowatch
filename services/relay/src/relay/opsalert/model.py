"""运维告警各层之间传的数据：取数结果 `Snapshot` 与判断结果 `Verdict`。全部不可变。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from contract import Severity
from relay.sharing import SharingReport

__all__ = [
    "Alert",
    "BackupState",
    "BackupStatus",
    "BlockState",
    "DiskState",
    "Finding",
    "Kind",
    "LoginState",
    "Member",
    "Message",
    "Snapshot",
    "SourceReport",
    "Verdict",
]


@dataclass(frozen=True, slots=True)
class SourceReport:
    """某个块的 `data_health` 里的一条。"""

    name: str
    ok: bool
    last_ok_ms: int | None
    error: str | None


@dataclass(frozen=True, slots=True)
class BlockState:
    name: str
    generated_ms: int
    cadence_s: int
    sources: tuple[SourceReport, ...] = ()


@dataclass(frozen=True, slots=True)
class LoginState:
    """各登录规则在自己的时间窗里的次数。来源 IP 只有归并后的网段与次数。"""

    global_limited: int = 0
    """全局名额用满、来源近期又没有登录过而被拒的次数。"""
    reserved_limited: int = 0
    """来源近期登录过、但预留名额也用完而被拒的次数。"""
    invalid_codes: int = 0
    limited_sources: int = 0
    networks: tuple[tuple[str, int], ...] = ()
    """（网段, 无效订阅码与被限速合计几次），多的在前。"""
    ip_lost: int = 0
    admin_invalid: int = 0
    admin_limited: int = 0


class BackupState(StrEnum):
    OFF = "off"  # 没有设置状态文件的路径
    MISSING = "missing"
    UNREADABLE = "unreadable"
    PRESENT = "present"


@dataclass(frozen=True, slots=True)
class BackupStatus:
    """备份脚本写的状态文件；只有 `PRESENT` 时后面几项才有意义。"""

    state: BackupState
    finished_ms: int | None = None
    ok: bool = False
    failures: int = 0
    shrunk: tuple[str, ...] = ()
    last_ok_ms: int | None = None


@dataclass(frozen=True, slots=True)
class DiskState:
    name: str
    free_bytes: int
    total_bytes: int

    @property
    def free_pct(self) -> float:
        return 100 * self.free_bytes / self.total_bytes if self.total_bytes else 100.0


@dataclass(frozen=True, slots=True)
class Snapshot:
    """一轮取到的全部事实。某一项是 None 表示这一轮没取到：相关规则维持现状。"""

    now_ms: int
    started_ms: int
    installed_ms: int
    """第一次带着运维告警启动的时刻；「从来没有备份过」从这里算起。"""
    blocks: tuple[BlockState, ...] | None
    logins: LoginState | None
    sharing: tuple[SharingReport, ...] | None
    backup: BackupStatus | None
    disks: tuple[DiskState, ...] | None
    never_ok_since: Mapping[tuple[str, str], int] = field(default_factory=dict)
    """（服务, 数据源）→ 从未成功过的源，中继第一次看到它失败的时刻。"""


@dataclass(frozen=True, slots=True)
class Member:
    """一件事牵涉的对象，如停更的那几个块。"""

    name: str
    since_ms: int | None = None
    """它自己从什么时候起不再正常；晚于事件开始的算「又坏了一个」，None 表示不必为它单独通知。"""


@dataclass(frozen=True, slots=True)
class Finding:
    """此刻成立的一件事。同一个 `key` 在恢复之前都是同一件。"""

    key: str
    rule_id: str
    severity: Severity
    label: str
    """对象的简称，进标题：服务名、数据源名、`#编号 标签`；没有对象的规则为空。"""
    lines: tuple[str, ...]
    members: tuple[Member, ...] = ()
    notice: bool = False
    """只提示一次：没有恢复消息，也不反复提醒。"""


@dataclass(frozen=True, slots=True)
class Verdict:
    """一轮判断的结果。既不在 `findings` 也没被「维持现状」的，就是已经不成立了。"""

    findings: tuple[Finding, ...] = ()
    held: frozenset[str] = frozenset()
    """说不准的键：已经报出去的先别当成恢复，没报的也先不报。"""
    held_rules: frozenset[str] = frozenset()
    """这一轮没法判断的规则，它名下的全部键同上。"""
    off_rules: frozenset[str] = frozenset()
    """没有启用的规则：名下还开着的悄悄关掉。"""


@dataclass(frozen=True, slots=True)
class Alert:
    """记在账上的一件事：从越线到恢复。`key` + `opened_ms` 唯一。"""

    key: str
    rule_id: str
    severity: Severity
    """这件事里出现过的最高一档：回落不通知，再升回来也不重复通知。"""
    label: str
    lines: tuple[str, ...]
    notice: bool
    opened_ms: int
    last_ms: int
    """最近一次判断时仍然成立的时刻。"""
    members: tuple[str, ...] = ()
    seen: tuple[tuple[str, int], ...] = ()
    """（对象, 最近一次见到它不正常的时刻）：好了没多久又坏的不当成「又坏了一个」。"""
    flapping: bool = False
    """恢复后很快又越线：要稳定更久才报恢复。"""
    clearing_ms: int | None = None
    """从什么时候起不再越线；还没稳定够久之前不算恢复。"""
    resolved_ms: int | None = None
    notified_ms: int | None = None
    """最近一次为它发消息的时刻；None 表示还没有通知过。"""
    event_id: str | None = None
    """最近那条消息的编号，用来核对有没有送达。"""


class Kind(StrEnum):
    OPENED = "opened"
    WORSE = "worse"
    REMINDER = "reminder"
    RESOLVED = "resolved"


@dataclass(frozen=True, slots=True)
class Message:
    """要发的一条消息：同一条规则、同一种变化，这一轮里合并成一条。"""

    kind: Kind
    rule_id: str
    alerts: tuple[Alert, ...]
