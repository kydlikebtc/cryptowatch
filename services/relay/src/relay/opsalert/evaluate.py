"""规则判断：取数结果 → 此刻哪些事成立（纯函数，门槛都来自规则文件）。

「不成立」要有依据：数据没取到、块自己已经停更、源还在失败只是没到时候，都算说不准，维持现状——
否则停更会让里面的数据源显得「恢复」了，中继重启也会把没修好的事报成已恢复。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from contract import Severity
from relay.knownnets import KNOWN_DAYS
from relay.opsalert.model import (
    BackupState,
    BackupStatus,
    BlockState,
    DiskState,
    Finding,
    Member,
    Snapshot,
    SourceReport,
    Verdict,
)
from relay.opsalert.publishers import publisher_of
from relay.opsalert.texts import fmt_gb, fmt_span
from relay.sharing import reasons_text
from sentinelkit import EngineCfg, RuleCfg

__all__ = ["evaluate"]

_S: Final = 1_000
_MIN: Final = 60 * _S
_HOUR: Final = 60 * _MIN
_GIB: Final = 1024**3
_NETWORKS_SHOWN: Final = 3
_ERROR_CHARS: Final = 80
_NEVER_BACKED_UP: Final = "ops_backup:never"


@dataclass(frozen=True, slots=True)
class _Ruling:
    """一条规则的结论。`None` 代替它表示这一轮没法判断。"""

    findings: tuple[Finding, ...] = ()
    held: frozenset[str] = frozenset()


# ---------------------------------------------------------------- 块停更


def _limit_ms(block: BlockState, rule: RuleCfg) -> int:
    return int(max(rule.param("min_age_s"), rule.param("cadence_x") * block.cadence_s) * _S)


def _is_fresh(snap: Snapshot, block: BlockState, rule: RuleCfg) -> bool:
    return snap.now_ms - block.generated_ms <= _limit_ms(block, rule)


def _is_stale(snap: Snapshot, block: BlockState, rule: RuleCfg) -> bool:
    """从盘上恢复的那份停在重启之前，所以最早从启动算起：每个块都有一个完整的期限等来新的一份。"""
    return snap.now_ms - max(block.generated_ms, snap.started_ms) > _limit_ms(block, rule)


def _stale_finding(snap: Snapshot, rule: RuleCfg, stale: list[BlockState], others: int) -> Finding:
    publisher = publisher_of(stale[0].name)
    oldest = max(snap.now_ms - block.generated_ms for block in stale)
    names = "、".join(block.name for block in stale)
    rest = f"这个服务另有 {others} 个块还没过期" if others else "这个服务的块已全部停更"
    return Finding(
        key=f"ops_block_stale:{publisher.key}",
        rule_id="ops_block_stale",
        severity=rule.severity,
        label=publisher.label,
        lines=(
            f"{publisher.label}（{publisher.key}）：{names}，最久 {fmt_span(oldest)}没有更新",
            f"{rest}。先看它的容器状态与日志",
        ),
        members=tuple(Member(block.name, block.generated_ms) for block in stale),
    )


def _block_stale(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.blocks is None:
        return None
    rule = cfg.rule("ops_block_stale")
    groups: defaultdict[str, list[BlockState]] = defaultdict(list)
    for block in snap.blocks:
        groups[publisher_of(block.name).key].append(block)
    findings: list[Finding] = []
    held: set[str] = set()
    for key, blocks in groups.items():
        stale = [block for block in blocks if _is_stale(snap, block, rule)]
        if stale:
            findings.append(_stale_finding(snap, rule, stale, len(blocks) - len(stale)))
        elif not all(_is_fresh(snap, block, rule) for block in blocks):
            held.add(f"ops_block_stale:{key}")
    return _Ruling(tuple(findings), frozenset(held))


# ---------------------------------------------------------------- 数据源


@dataclass(frozen=True, slots=True)
class _Seen:
    """某个服务对一个数据源最近的一次报告。"""

    report: SourceReport
    generated_ms: int
    fresh: bool


def _latest_reports(snap: Snapshot, rule: RuleCfg) -> Mapping[tuple[str, str], _Seen]:
    """同一个源会出现在一个服务的好几个块里，慢块里的那份可能早就过时：只看最近的。"""
    latest: dict[tuple[str, str], _Seen] = {}
    for block in snap.blocks or ():
        fresh = _is_fresh(snap, block, rule)
        for report in block.sources:
            key = (publisher_of(block.name).key, report.name)
            known = latest.get(key)
            if known is None or block.generated_ms > known.generated_ms:
                latest[key] = _Seen(report, block.generated_ms, fresh)
    return latest


def _down_for(snap: Snapshot, key: tuple[str, str], seen: _Seen, rule: RuleCfg) -> str | None:
    """这个源断了多久（给人看的）；没断或还没到时候为 None。"""
    last_ok_ms = seen.report.last_ok_ms
    if last_ok_ms is not None:
        gone_ms = snap.now_ms - last_ok_ms
        return f"{fmt_span(gone_ms)}没有成功" if gone_ms > rule.param("down_s") * _S else None
    failing_ms = snap.now_ms - snap.never_ok_since.get(key, snap.now_ms)
    if failing_ms <= rule.param("never_ok_s") * _S:
        return None
    return f"从未成功，已失败 {fmt_span(failing_ms)}"


def _source_down(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.blocks is None:
        return None
    rule = cfg.rule("ops_source_down")
    lines: defaultdict[str, list[str]] = defaultdict(list)
    held: set[str] = set()
    for key, seen in _latest_reports(snap, cfg.rule("ops_block_stale")).items():
        service, source = key
        if seen.fresh and seen.report.ok:
            continue
        down = _down_for(snap, key, seen, rule) if seen.fresh else None
        if down is None:
            held.add(f"ops_source_down:{source}")
            continue
        error = (seen.report.error or "没有说明原因")[:_ERROR_CHARS]
        lines[source].append(f"{source}（{_service_label(snap, service)}）：{down}，{error}")
    findings = tuple(
        Finding(
            key=f"ops_source_down:{source}",
            rule_id="ops_source_down",
            severity=rule.severity,
            label=source,
            lines=tuple(texts),
        )
        for source, texts in lines.items()
    )
    return _Ruling(findings, frozenset(held) - {finding.key for finding in findings})


def _service_label(snap: Snapshot, service: str) -> str:
    labels = (publisher_of(block.name) for block in snap.blocks or ())
    return next((p.label for p in labels if p.key == service), service)


# ---------------------------------------------------------------- 登录


def _single(rule_id: str, rule: RuleCfg, *lines: str) -> _Ruling:
    return _Ruling((Finding(rule_id, rule_id, rule.severity, "", lines),))


def _window(rule: RuleCfg) -> str:
    return f"最近 {rule.param('window_min'):.0f} 分钟"


def _login_global_limited(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.logins is None:
        return None
    rule, known = cfg.rule("ops_login_global_limited"), snap.logins.reserved_limited
    count = snap.logins.global_limited + known
    if count < rule.param("min_count"):
        return _Ruling()
    who = (
        f"其中 {known} 次来自近 {KNOWN_DAYS} 天登录过的网段：预留名额也用完了，这期间谁都登录不进来"
        if known
        else f"近 {KNOWN_DAYS} 天登录过的网段走预留名额，仍能登录；新来源要等名额空出来"
    )
    return _single(
        "ops_login_global_limited",
        rule,
        f"{_window(rule)}因全局名额用完拒绝了 {count} 次登录。{who}",
        "已经登录的用户不受影响。来源见管理后台的登录审计",
    )


def _login_bruteforce(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.logins is None:
        return None
    rule, logins = cfg.rule("ops_login_bruteforce"), snap.logins
    if logins.invalid_codes < rule.param("min_invalid") and (
        logins.limited_sources < rule.param("min_limited_sources")
    ):
        return _Ruling()
    lines = [
        f"{_window(rule)}无效订阅码 {logins.invalid_codes} 次，"
        f"被限速的来源 {logins.limited_sources} 个"
    ]
    if logins.networks:
        shown = "、".join(f"{net}（{n} 次）" for net, n in logins.networks[:_NETWORKS_SHOWN])
        lines.append(f"最多的网段：{shown}")
    return _single("ops_login_bruteforce", rule, *lines)


def _client_ip_lost(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.logins is None:
        return None
    rule, count = cfg.rule("ops_client_ip_lost"), snap.logins.ip_lost
    if count < rule.param("min_count"):
        return _Ruling()
    return _single(
        "ops_client_ip_lost",
        rule,
        f"{_window(rule)}有 {count} 个请求经代理进来，看到的却是内网地址",
        "所有用户会共用一个登录限速名额，审计里的来源也没有意义。见 README「真实客户端 IP」",
    )


def _admin_login_failed(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.logins is None:
        return None
    rule, logins = cfg.rule("ops_admin_login_failed"), snap.logins
    if logins.admin_invalid < rule.param("min_count"):
        return _Ruling()
    return _single(
        "ops_admin_login_failed",
        rule,
        f"{_window(rule)}管理后台口令错误 {logins.admin_invalid} 次，"
        f"另有 {logins.admin_limited} 次被限速",
        "不是自己输错的话，检查管理端口的来源白名单，并更换 RELAY_ADMIN_TOKEN",
    )


def _code_sharing(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.sharing is None:
        return None
    rule = cfg.rule("ops_code_sharing")
    return _Ruling(
        tuple(
            Finding(
                key=f"ops_code_sharing:{report.code_id}",
                rule_id="ops_code_sharing",
                severity=rule.severity,
                label=f"#{report.code_id} {report.label}",
                lines=(f"#{report.code_id} {report.label}：{reasons_text(report)}。仅供参考",),
                notice=True,
            )
            for report in snap.sharing
            if report.suspected
        )
    )


# ---------------------------------------------------------------- 备份与磁盘


def _backup_lines(snap: Snapshot, status: BackupStatus, rule: RuleCfg) -> Iterable[str]:
    if status.state is BackupState.UNREADABLE:
        yield "备份脚本写的状态文件读不出来，不知道最近有没有备份成功"
        return
    now_ms, finished_ms = snap.now_ms, status.finished_ms or 0
    if not status.ok:
        last = (
            f"上次成功是 {fmt_span(now_ms - status.last_ok_ms)}前"
            if status.last_ok_ms is not None
            else "还没有成功过"
        )
        ago = fmt_span(now_ms - finished_ms)
        yield f"{ago}前的那次备份有 {status.failures} 项失败，{last}。原因见备份日志"
    elif now_ms - finished_ms > rule.param("max_age_h") * _HOUR:
        yield f"已经 {fmt_span(now_ms - finished_ms)}没有备份了，看看定时任务是否还在"
    if status.shrunk:
        names = "、".join(status.shrunk)
        yield f"{names} 库比之前的备份小了一半以上，可能被清空过；缩水前的那份没有删"


def _backup(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    status, rule = snap.backup, cfg.rule("ops_backup")
    if status is None:
        return None
    if status.state is BackupState.MISSING:
        # 文件没了不等于备份好了：之前报过的失败维持现状。
        held = frozenset({"ops_backup"})
        waited_ms = snap.now_ms - snap.installed_ms
        if waited_ms <= rule.param("first_h") * _HOUR:
            return _Ruling(held=held)
        line = f"启用 {fmt_span(waited_ms)}了，还没有做过备份。设置方法见 README 的备份一节"
        never = Finding(_NEVER_BACKED_UP, "ops_backup", rule.severity, "", (line,), notice=True)
        return _Ruling((never,), held)
    lines = tuple(_backup_lines(snap, status, rule))
    return _single("ops_backup", rule, *lines) if lines else _Ruling()


def _disk_severity(disk: DiskState, rule: RuleCfg) -> Severity | None:
    if disk.total_bytes <= 0:
        return None  # 有的文件系统不报告容量
    if _is_low(disk, rule, "alert"):
        return "alert"
    return rule.severity if _is_low(disk, rule, "warn") else None


def _is_low(disk: DiskState, rule: RuleCfg, level: str) -> bool:
    """百分比与绝对值同时越线，或绝对值低过底线。

    只看百分比，大硬盘会一直误报（1.8 TB 剩 7% 还够用很久）；只看绝对值，小硬盘报得太晚。
    """
    free_gb = disk.free_bytes / _GIB
    if free_gb < rule.param(f"{level}_gb"):
        return True
    is_small_share = disk.free_pct < rule.param(f"{level}_pct")
    return is_small_share and free_gb < rule.param(f"{level}_pct_gb")


def _disk_low(snap: Snapshot, cfg: EngineCfg) -> _Ruling | None:
    if snap.disks is None:
        return None
    rule = cfg.rule("ops_disk_low")
    return _Ruling(
        tuple(
            Finding(
                key=f"ops_disk_low:{disk.name}",
                rule_id="ops_disk_low",
                severity=severity,
                label=disk.name,
                lines=(
                    f"{disk.name}所在磁盘只剩 {fmt_gb(disk.free_bytes)}"
                    f"（{disk.free_pct:.1f}%，共 {fmt_gb(disk.total_bytes)}）",
                ),
            )
            for disk in snap.disks
            if (severity := _disk_severity(disk, rule)) is not None
        )
    )


# ---------------------------------------------------------------- 汇总

_CHECKS: Final[Mapping[str, Callable[[Snapshot, EngineCfg], _Ruling | None]]] = {
    "ops_block_stale": _block_stale,
    "ops_source_down": _source_down,
    "ops_login_global_limited": _login_global_limited,
    "ops_login_bruteforce": _login_bruteforce,
    "ops_client_ip_lost": _client_ip_lost,
    "ops_admin_login_failed": _admin_login_failed,
    "ops_code_sharing": _code_sharing,
    "ops_backup": _backup,
    "ops_disk_low": _disk_low,
}


def _is_off(rule_id: str, snap: Snapshot, cfg: EngineCfg) -> bool:
    no_backup_path = snap.backup is not None and snap.backup.state is BackupState.OFF
    return not cfg.rule(rule_id).enabled or (rule_id == "ops_backup" and no_backup_path)


def evaluate(snap: Snapshot, cfg: EngineCfg) -> Verdict:
    off = frozenset(rule_id for rule_id in _CHECKS if _is_off(rule_id, snap, cfg))
    rulings = {
        rule_id: check(snap, cfg) for rule_id, check in _CHECKS.items() if rule_id not in off
    }
    known = [ruling for ruling in rulings.values() if ruling is not None]
    return Verdict(
        findings=tuple(finding for ruling in known for finding in ruling.findings),
        held=frozenset(key for ruling in known for key in ruling.held),
        held_rules=frozenset(rule_id for rule_id, ruling in rulings.items() if ruling is None),
        off_rules=off,
    )
