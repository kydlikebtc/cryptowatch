"""留空等同没设：只去掉空值，例外照旧保留。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from common.envvars import blank_is_unset


@dataclass
class _Source:
    env_vars: Mapping[str, str | None] = field(default_factory=dict)


def test_blank_values_are_dropped_and_the_rest_is_untouched() -> None:
    source = _Source({"a": "", "b": "  \t", "c": "0", "d": " x ", "e": None, "f": "false"})
    assert blank_is_unset(source) is source
    assert source.env_vars == {"c": "0", "d": " x ", "e": None, "f": "false"}


def test_named_variables_keep_their_blank_whatever_the_case() -> None:
    source = _Source({"foo_db_url": "", "BAR_PATH": " ", "baz": ""})
    blank_is_unset(source, keep=("FOO_DB_URL", "bar_path", "NOT_SET"))
    assert source.env_vars == {"foo_db_url": "", "BAR_PATH": " "}


def test_an_empty_environment_stays_empty() -> None:
    assert blank_is_unset(_Source()).env_vars == {}
