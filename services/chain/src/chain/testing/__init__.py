"""测试替身与样例构造器：不连网、不落盘，供本包各模块的单测与集成测试共用。

生产代码不许 import 本模块。需要新的构造器时加在自己的测试目录里，不要改这里的既有签名。
"""

from chain.testing.checks import assert_no_full_address, full_addresses_in
from chain.testing.clock import ManualClock
from chain.testing.factories import (
    BASE_PRICE,
    NOW_MS,
    default_rules,
    make_account,
    make_address_row,
    make_bar,
    make_bars,
    make_ctx,
    make_fill,
    make_leader_row,
    make_oi_points,
    make_position,
    make_position_cur,
    make_ratio_points,
    make_settings,
    make_tracked,
    make_trade,
    synthetic_address,
)
from chain.testing.fakes_cex import (
    FakeBigTradeStream,
    FakeBinance,
    FakeBybit,
    FakeCexCollector,
    FakeOkx,
)
from chain.testing.fakes_hl import FakeBudget, FakeHlInfo, FakeHlStream, FakeLeaderboard
from chain.testing.fakes_market import FakeMarketReader
from chain.testing.memory_store import MemoryChainStore

__all__ = [
    "BASE_PRICE",
    "NOW_MS",
    "FakeBigTradeStream",
    "FakeBinance",
    "FakeBudget",
    "FakeBybit",
    "FakeCexCollector",
    "FakeHlInfo",
    "FakeHlStream",
    "FakeLeaderboard",
    "FakeMarketReader",
    "FakeOkx",
    "ManualClock",
    "MemoryChainStore",
    "assert_no_full_address",
    "default_rules",
    "full_addresses_in",
    "make_account",
    "make_address_row",
    "make_bar",
    "make_bars",
    "make_ctx",
    "make_fill",
    "make_leader_row",
    "make_oi_points",
    "make_position",
    "make_position_cur",
    "make_ratio_points",
    "make_settings",
    "make_tracked",
    "make_trade",
    "synthetic_address",
]
