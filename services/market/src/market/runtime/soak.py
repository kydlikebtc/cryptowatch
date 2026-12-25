"""行情服务的长稳跑：造一份装满的行情库，离线跑几十轮，看每轮多久、占多少内存。

    python -m market.runtime.soak [--days 220] [--rounds 60] [--slowdown 3] [--json]

不连外网，不读环境变量，不碰正在用的库：数据源是假的、中继由本进程自己应答，库建在临时目录里，跑完
就删（`--keep` 留着）。除此之外都是线上那一套——同样的装配、同样的一轮、同样的规则，P2、P4 与原始
归档都开着。

模拟时刻从某个周一零点前不久开始、每轮往前拨一个主周期：小时、4 小时、日、周的边界都会跨过去，
这几处的活最重。灌库放在单独的进程里做，内存读数只含跑轮次的这一个进程。

退出码：0 在预算内；1 超预算、有哪一轮没跑成，或跑不起来；2 参数有误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import httpx
from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from sqlalchemy import Connection

from common.logging import configure, get_logger
from common.process import peak_rss_mb, rss_mb
from market.config import Settings
from market.p4.panel_job import load_factors
from market.p4.score_rules import load_bound
from market.p4.storage import open_p4_store
from market.p4.wiring import P4Inputs, connect_p4
from market.rules import MarketRules, load_rules
from market.runtime.cycle import Service
from market.runtime.raw_archive import RawArchiver, build_raw_archiver
from market.runtime.soak_db import SeedPlan, seed
from market.runtime.soak_report import Budget, RoundStat, SoakReport, render
from market.runtime.soak_sources import build_soak_sources
from market.runtime.soak_tape import LIQ_VENUES, TRADE_SERIES, PriceTape
from market.runtime.tuning import DAY_MS, MINUTE_MS, Tuning
from market.runtime.wiring import build_publisher, build_service, load_p2_rules
from market.storage.repo import MarketRepo, open_repo
from quant.outcomes import load_outcome_rules

__all__ = ["SoakPlan", "main", "run_soak"]

_log = get_logger("market.soak")

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
_SYMBOL: Final = "BTC"
_MONDAY_MS: Final = 1_797_811_200_000
"""2026-12-21 00:00 UTC，周一。固定不变，两次跑才能直接比。"""
_LEAD_MIN: Final = 30
"""最多从零点前几分钟开始。"""
_OFFSET_MS: Final = 5_000
"""每轮在整分钟之后几秒开始，与线上一样不会正好踩在整点上。"""
_TAPE_BACK_DAYS: Final = 1450
"""走势至少往回造这么多天：200 根周线要用到。"""
_MB: Final = 1024 * 1024
_MB_PER_DAY: Final = 12
"""灌一天大约占多少磁盘（含 WAL 与余量），开跑前据此看放不放得下。"""


@dataclass(frozen=True, slots=True)
class SoakPlan:
    """跑多大一份、跑几轮。

    Attributes:
        days: 库里灌几天。
        rounds: 头一轮之外再跑几轮。
        history_days: 可回灌的因子与长回放样本另有几天的长历史。
        budget: 预算与折算。
    """

    days: int = 220
    rounds: int = 60
    history_days: int = 2300
    budget: Budget = field(default_factory=Budget)

    @property
    def start_ms(self) -> int:
        """头一轮的模拟时刻所在的整分钟，也是灌库的终点。"""
        return _MONDAY_MS - min(_LEAD_MIN, self.rounds // 2) * MINUTE_MS

    def tape(self) -> PriceTape:
        back = max(self.days + 1, _TAPE_BACK_DAYS)
        ahead_ms = (self.rounds + 60) * MINUTE_MS
        return PriceTape.build(_SYMBOL, self.start_ms - back * DAY_MS, self.start_ms + ahead_ms)


class _SealedSettings(Settings):
    """只认传进来的值：环境里的库地址、推送渠道、规则路径一概不看。"""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


@dataclass(slots=True)
class _Clock:
    """由轮次往前拨的时钟。"""

    ms: int

    def now_ms(self) -> int:
        return self.ms


def _settings(folder: Path, days: int) -> Settings:
    return _SealedSettings(
        MARKET_DB_URL=f"sqlite:///{folder / 'market.db'}",
        MARKET_RAW_ARCHIVE_DB_URL=f"sqlite:///{folder / 'market_raw.db'}",
        MARKET_STATUS_PATH=folder / "market.status.json",
        MARKET_SYMBOL=_SYMBOL,
        MARKET_RETENTION_DAYS=max(days, 220),
        RELAY_INGEST_URL="http://relay.invalid",
        RELAY_INGEST_SECRET=SecretStr("soak-only"),  # 只签给本进程自己的应答器
    )


# ------------------------------------------------------------ 灌库
def _fill(folder: str, plan: SoakPlan) -> None:
    """建库并灌满。在单独的进程里跑。"""
    configure("market-soak-fill", level="WARNING")
    settings = _settings(Path(folder), plan.days)
    repo = open_repo(settings.db_url)
    try:
        seed(
            repo,
            open_p4_store(repo, _SYMBOL, plan.start_ms),
            load_bound(settings.scorer_live),
            plan.tape(),
            SeedPlan(plan.start_ms, plan.days, plan.history_days),
            factors=load_factors(None),
            windows_h=load_outcome_rules().windows_h,
            rule_version=load_p2_rules(settings).sentinels.rule_version,
        )
    finally:
        repo.close()


def _fill_apart(folder: Path, plan: SoakPlan) -> float:
    """另起一个进程灌库，返回用了多少秒。

    Raises:
        RuntimeError: 灌库失败；原因已由那个进程打到标准错误。
    """
    started = time.perf_counter()
    child = multiprocessing.get_context("spawn").Process(target=_fill, args=(str(folder), plan))
    child.start()
    try:
        child.join()
    finally:
        if child.is_alive():  # 被 Ctrl-C 打断：别留一个还在写的进程
            child.terminate()
            child.join()
    if child.exitcode != 0:
        raise RuntimeError(f"灌库失败，退出码 {child.exitcode}")
    return time.perf_counter() - started


def _row_counts(repo: MarketRepo) -> dict[str, int]:
    """各表现有多少行。"""
    found: dict[str, int] = {}

    def run(conn: Connection) -> None:
        execute = conn.exec_driver_sql
        names = [row[0] for row in execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for name in names:
            count = int(execute(f'SELECT count(*) FROM "{name}"').scalar_one())  # noqa: S608 表名来自库自身
            if count:
                found[name] = count

    repo._db.read("soak_row_counts", run)
    return found


# ------------------------------------------------------------ 跑轮次
class _Runner:
    """逐轮往前跑，记下每轮的读数。"""

    def __init__(
        self, service: Service, repo: MarketRepo, archiver: RawArchiver, tape: PriceTape,
        clock: _Clock,
    ) -> None:  # fmt: skip
        self._service = service
        self._repo = repo
        self._tape = tape
        self._clock = clock
        self._marks: list[tuple[str, float]] = []
        service.mark = lambda stage: self._marks.append((stage, time.perf_counter()))
        service.archive = archiver.after_cycle

    def _stream_minute(self) -> None:
        """成交流与强平流刚走完的那一分钟；线上由常驻的流写，这里替它们写。"""
        minute = self._clock.ms // MINUTE_MS * MINUTE_MS - MINUTE_MS
        tape = self._tape
        self._repo.upsert_trade_buckets([tape.trades(v, m, minute) for v, m in TRADE_SERIES])
        self._repo.upsert_liq_buckets([tape.liquidations(v, minute) for v in LIQ_VENUES])

    async def step(self) -> RoundStat:
        """跑一轮，再把时钟拨到下一轮。"""
        self._stream_minute()
        self._marks.clear()
        at_ms, wall, cpu = self._clock.ms, time.perf_counter(), time.process_time()
        report = await self._service.run_cycle()
        done = RoundStat(
            at_ms=at_ms,
            wall_s=time.perf_counter() - wall,
            cpu_s=time.process_time() - cpu,
            rss_mb=rss_mb(),
            blocks=len(report.blocks),
            failed=report.failed,
            published=report.published,
            stages=self._stages(wall),
        )
        _log.info("soak_round", at_ms=at_ms, wall_s=round(done.wall_s, 3), rss_mb=done.rss_mb,
                  blocks=done.blocks, failed=list(done.failed))  # fmt: skip
        self._clock.ms += round(self._service.cadences.main_s * 1000)
        return done

    def _stages(self, started: float) -> dict[str, float]:
        found: dict[str, float] = {}
        for stage, at in self._marks:
            found[stage] = at - started
            started = at
        return found


def _answer(_request: httpx.Request) -> httpx.Response:
    """中继的应答：照单全收。信封仍然照常序列化、签名。"""
    return httpx.Response(200, json={"ok": True})


def _assemble(
    settings: Settings, rules: MarketRules, repo: MarketRepo, client: httpx.AsyncClient,
    clock: _Clock, tape: PriceTape,
) -> tuple[Service, RawArchiver]:  # fmt: skip
    """与 `market run` 同一套装配，只换掉数据源与中继；推送渠道不装。"""
    tuning, p2_rules = Tuning(), load_p2_rules(settings)
    service = build_service(
        settings, rules, build_soak_sources(tape, clock), repo,
        build_publisher(settings, client, clock), clock, tuning, p2_rules=p2_rules,
    )  # fmt: skip
    service.p4 = connect_p4(P4Inputs(settings, rules, p2_rules.structure, repo, clock, rest=None))
    service.p4.follow(service.p2)
    archiver = build_raw_archiver(settings, repo, rules, tuning)
    if archiver is None:
        raise RuntimeError("原始归档没有装上")
    return service, archiver


async def _run_rounds(folder: Path, plan: SoakPlan, seed_s: float) -> SoakReport:
    settings, rules = _settings(folder, plan.days), load_rules()
    clock, tape = _Clock(plan.start_ms + _OFFSET_MS), plan.tape()
    repo = open_repo(settings.db_url)
    # 全程不出网：应答是造的，也不看系统代理
    fake = httpx.MockTransport(_answer)
    async with httpx.AsyncClient(transport=fake, trust_env=False) as client:
        service, archiver = _assemble(settings, rules, repo, client, clock, tape)
        rows, db_mb = _row_counts(repo), (folder / "market.db").stat().st_size / _MB
        base = rss_mb()
        try:
            runner = _Runner(service, repo, archiver, tape, clock)
            service.p2_wait = True  # 头一轮等结构状态重建完；线上在后台做，之后各轮都不再等
            first = await runner.step()
            service.p2_wait = False
            rounds = tuple([await runner.step() for _ in range(plan.rounds)])
        finally:
            await archiver.aclose()
            await service.p4.aclose()
            if service.p2 is not None:
                await service.p2.aclose()
            repo.close()
    return SoakReport(
        days=plan.days, history_days=plan.history_days, rows=rows, db_mb=db_mb, seed_s=seed_s,
        first=first, rounds=rounds, base_rss_mb=base, peak_rss_mb=peak_rss_mb(),
        cores=os.cpu_count(), budget=plan.budget,
    )  # fmt: skip


def run_soak(
    folder: Path, plan: SoakPlan, *, fill: Callable[[Path, SoakPlan], float] = _fill_apart
) -> SoakReport:
    """在 `folder` 里建库、灌满、跑完全部轮次。

    Args:
        fill: 灌库的函数，返回用了多少秒；测试里换成同进程的，省掉起进程的时间。
    """
    return asyncio.run(_run_rounds(folder, plan, fill(folder, plan)))


# ------------------------------------------------------------ 命令行
def _at_least(minimum: float) -> Callable[[str], float]:
    def parse(text: str) -> float:
        value = float(text)
        if not value >= minimum:
            raise argparse.ArgumentTypeError(f"不能小于 {minimum:g}")
        return value

    return parse


def _whole(minimum: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        value = int(text)
        if value < minimum:
            raise argparse.ArgumentTypeError(f"不能小于 {minimum}")
        return value

    return parse


def _parser() -> argparse.ArgumentParser:
    plan, budget = SoakPlan(), Budget()
    parser = argparse.ArgumentParser(
        prog="python -m market.runtime.soak", description="行情服务的长稳跑（离线，不连外网）"
    )
    parser.add_argument("--days", type=_whole(2), default=plan.days, help="库里灌几天")
    parser.add_argument("--rounds", type=_whole(1), default=plan.rounds, help="跑几轮")
    parser.add_argument(
        "--history-days", type=_whole(0), default=plan.history_days,
        help="可回灌的因子与长回放样本另有几天的长历史",
    )  # fmt: skip
    parser.add_argument(
        "--slowdown", type=_at_least(0.1), default=budget.slowdown,
        help="目标机单核比这台慢几倍，读数乘上它再与预算比；直接在目标机上跑时填 1",
    )  # fmt: skip
    parser.add_argument("--workdir", type=Path, help="在哪个目录下建临时目录；默认系统临时目录")
    parser.add_argument("--keep", action="store_true", help="跑完不删临时目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--verbose", action="store_true", help="把服务自己的日志也打出来")
    return parser


def _room(where: Path, plan: SoakPlan) -> str | None:
    """磁盘放不下就说明原因；放得下为 None。"""
    need = plan.days * _MB_PER_DAY + 500
    free = shutil.disk_usage(where).free // _MB
    return None if free >= need else f"{where} 只剩 {free} MB，大约要 {need} MB"


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    configure("market-soak", level="INFO" if args.verbose else "ERROR")
    plan = SoakPlan(args.days, args.rounds, args.history_days, Budget(slowdown=args.slowdown))
    where = args.workdir or Path(tempfile.gettempdir())
    if not where.is_dir():
        parser.error(f"目录不存在: {where}")
    if (short := _room(where, plan)) is not None:
        sys.stderr.write(f"磁盘空间不够: {short}\n")
        return EXIT_FAILED
    folder = Path(tempfile.mkdtemp(prefix="market-soak-", dir=where))
    try:
        report = run_soak(folder, plan)
    except Exception as exc:
        _log.exception("soak_failed", error=type(exc).__name__)
        return EXIT_FAILED
    finally:
        if args.keep:
            sys.stderr.write(f"临时目录留着: {folder}\n")
        else:
            shutil.rmtree(folder, ignore_errors=True)
    text = json.dumps(report.as_dict(), ensure_ascii=False) if args.json else render(report)
    sys.stdout.write(f"{text}\n")
    return EXIT_FAILED if report.problems() else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
