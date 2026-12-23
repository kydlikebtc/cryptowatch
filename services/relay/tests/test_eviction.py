"""设备淘汰策略（纯函数）。"""

from __future__ import annotations

import pytest

from relay.eviction import pick_session_to_evict
from relay.models import EvictionPolicy, Session


def _s(sid: int, created: int, seen: int) -> Session:
    return Session(
        id=sid,
        code_id=1,
        token_hash=f"h{sid}",
        created_at=created,
        last_seen_at=seen,
        user_agent="ua",
        ip="198.51.100.1",
    )


SESSIONS = (
    _s(1, created=100, seen=900),
    _s(2, created=200, seen=300),
    _s(3, created=300, seen=500),
)


def test_least_recently_active_picks_oldest_last_seen() -> None:
    picked = pick_session_to_evict(SESSIONS, EvictionPolicy.LEAST_RECENTLY_ACTIVE)
    assert picked.id == 2


def test_oldest_login_picks_oldest_created() -> None:
    assert pick_session_to_evict(SESSIONS, EvictionPolicy.OLDEST_LOGIN).id == 1


def test_order_of_input_does_not_matter() -> None:
    reversed_sessions = tuple(reversed(SESSIONS))
    assert pick_session_to_evict(reversed_sessions, EvictionPolicy.LEAST_RECENTLY_ACTIVE).id == 2
    assert pick_session_to_evict(reversed_sessions, EvictionPolicy.OLDEST_LOGIN).id == 1


@pytest.mark.parametrize("policy", list(EvictionPolicy))
def test_tie_breaks_on_lowest_id(policy: EvictionPolicy) -> None:
    tied = (_s(7, 100, 100), _s(5, 100, 100), _s(9, 100, 100))
    assert pick_session_to_evict(tied, policy).id == 5


def test_does_not_mutate_input() -> None:
    sessions = list(SESSIONS)
    pick_session_to_evict(sessions, EvictionPolicy.OLDEST_LOGIN)
    assert sessions == list(SESSIONS)


def test_empty_raises() -> None:
    with pytest.raises(ValueError, match="会话"):
        pick_session_to_evict((), EvictionPolicy.OLDEST_LOGIN)
