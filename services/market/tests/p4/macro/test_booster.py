"""`E_btc_qqq`：与因子函数逐值相同、不看未来、算不出来写明原因、坏了不连累别的。"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from contract import Booster, RangeBlock, samples
from market.config import Settings
from market.p4.macro.booster import BOOSTER_ID, QqqBooster, build_booster
from market.p4.macro.setup import load_setup
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.asof import AsOf
from quant.factors.external import btc_minus_qqq
from quant.factors.spec import load_factor_set
from quant.series import HOUR_MS

from .job_rig import NOW, TOP, World, qqq_week

SPEC = load_factor_set().by_id()[BOOSTER_ID]


@pytest.fixture
def world(repo: MarketRepo, store: P4Store, settings: Settings) -> World:
    return World(repo, store, settings)


@pytest.fixture
def booster(settings: Settings) -> QqqBooster:
    built = build_booster(load_setup(settings), settings)
    assert built is not None
    return built


def _compute(booster: QqqBooster, world: World, now_ms: int = NOW) -> Booster:
    return booster.compute(now_ms, world.deps(now_ms).reader)


def test_value_is_exactly_what_the_factor_function_gives(world: World, booster: QqqBooster) -> None:
    world.add_qqq()
    world.add_btc()
    out = _compute(booster, world)
    direct = btc_minus_qqq(AsOf(world.deps(NOW).reader, TOP, strict=True), TOP, SPEC.params)
    assert out.value == direct.raw
    assert out.value == pytest.approx((math.log(1.1) - math.log(1.02)) * 100)
    assert (out.available, out.label) == (True, SPEC.label)
    assert (
        out.reading
        == "近 7 天比纳指强 7.6 个百分点（按对数收益）；纳指用 QQQUSDT 永续代理，非官方行情"
    )


@pytest.mark.parametrize(
    ("btc", "words"),
    [
        (95_000.0, "比纳指弱 7.1 个百分点（按对数收益）"),
        (102_100.0, "基本同步，相差 0.1 个百分点（按对数收益）"),
    ],
)
def test_wording_follows_the_sign(
    world: World, booster: QqqBooster, btc: float, words: str
) -> None:
    world.add_qqq()
    world.add_btc(now=btc)
    assert words in _compute(booster, world).reading


def test_the_grid_moves_only_after_the_settle_time(
    world: World, booster: QqqBooster, settings: Settings
) -> None:
    world.add_qqq(*qqq_week(TOP + HOUR_MS, now=999.0), *qqq_week(TOP))
    world.add_btc()
    world.add_btc(now=50_000.0, at_ms=TOP + HOUR_MS)
    first = _compute(booster, world)
    settle = settings.p4_panel_settle_s * 1000
    # 下一格的数据已经在库里，但还没到面板换格的时刻：不许提前用
    assert _compute(booster, world, TOP + HOUR_MS + settle - 1) == first
    moved = _compute(booster, world, TOP + HOUR_MS + settle)
    assert moved.value is not None
    assert moved.value < 0


def test_later_data_never_changes_an_earlier_reading(
    world: World, settings: Settings, booster: QqqBooster
) -> None:
    world.add_qqq()
    world.add_btc()
    before = _compute(booster, world)
    world.add_qqq(*qqq_week(TOP + 5 * HOUR_MS, now=1.0)[-5:])
    world.add_btc(now=1.0, at_ms=TOP + 5 * HOUR_MS)
    again = build_booster(load_setup(settings), settings)
    assert again is not None
    assert _compute(again, world) == before


def test_missing_inputs_are_explained(world: World, booster: QqqBooster) -> None:
    assert _compute(booster, world).reading == "暂无数据：缺少 BTC 或纳指代理的价格"
    world.add_btc()
    world.add_qqq(*qqq_week()[-5:])  # 只有最近几小时，还没有一周前的对照
    out = _compute(booster, world)
    assert (out.available, out.value) == (False, None)
    assert out.reading == "积累中：还没有 7 天前的对照价格"
    world.add_qqq()  # 历史补齐，同一格马上就能算出来
    assert _compute(booster, world).available


def test_stale_proxy_price_is_not_used(world: World, booster: QqqBooster) -> None:
    world.add_btc()
    world.add_qqq(*qqq_week(TOP - 3 * HOUR_MS))
    assert _compute(booster, world).reading == "价格没有及时更新，本小时不计算"


def test_disabled_source_and_disabled_factor(world: World, settings: Settings) -> None:
    world.add_btc()
    world.add_qqq()
    off = settings.model_copy(update={"macro_sources": ("bitview",)})
    built = build_booster(load_setup(off), off)
    assert built is not None
    assert _compute(built, world).reading == "未接入：部署配置没有启用该来源"
    retired = QqqBooster(
        SPEC.model_copy(update={"enabled": False}), load_setup(settings), settle_ms=0
    )
    assert _compute(retired, world).reading == "因子规则里已停用"


def test_patch_touches_only_its_own_entry(world: World, booster: QqqBooster) -> None:
    world.add_qqq()
    world.add_btc()
    block = samples.build_range_block()
    patched = booster.patch(block, NOW, world.deps(NOW).reader)
    assert RangeBlock.model_validate(patched.model_dump(mode="json")) == patched
    changed = [
        old.id
        for old, new in zip(block.wave.boosters, patched.wave.boosters, strict=True)
        if old != new
    ]
    assert changed == [BOOSTER_ID]
    assert patched.model_copy(update={"wave": block.wave}) == block


def test_unreadable_factor_rules_only_disable_the_booster(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = settings.model_copy(update={"p4_rules_dir": tmp_path})
    assert build_booster(load_setup(settings), broken) is None
    assert "btc_qqq_disabled" in caplog.messages
