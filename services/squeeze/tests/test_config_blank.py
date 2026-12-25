"""环境变量留空等同没设；空值另有含义的照旧。"""

from __future__ import annotations

import pytest

from squeeze.collectors.config import CollectorSettings
from squeeze.config import ConfigError, Settings, load_settings
from squeeze.tools import ToolSettings

HAS_MEANING = {
    "SQUEEZE_STATUS_PATH": ("status_path", None),  # 不写状态文件
}
REQUIRED = "RELAY_INGEST_SECRET"
ALL_NAMES = sorted(str(info.validation_alias) for info in Settings.model_fields.values())


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ALL_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(REQUIRED, "blank-test-secret")
    return monkeypatch


@pytest.mark.parametrize("name", [n for n in ALL_NAMES if n not in HAS_MEANING and n != REQUIRED])
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_is_the_same_as_unset(env: pytest.MonkeyPatch, name: str, blank: str) -> None:
    """数值不当成 0（看门狗不会因此关掉），开关不当成关，也不拒绝启动。"""
    unset = load_settings()
    env.setenv(name, blank)
    assert load_settings() == unset


@pytest.mark.parametrize("name", sorted(HAS_MEANING))
@pytest.mark.parametrize("blank", ["", "  "])
def test_a_blank_that_means_something_still_does(
    env: pytest.MonkeyPatch, name: str, blank: str
) -> None:
    field, value = HAS_MEANING[name]
    default = getattr(load_settings(), field)
    env.setenv(name, blank)
    assert getattr(load_settings(), field) == value
    assert default != value, "默认值就是空的话不必列为例外"


def test_everything_blank_at_once_starts(env: pytest.MonkeyPatch) -> None:
    unset = load_settings()
    for name in ALL_NAMES:
        if name != REQUIRED:
            env.setenv(name, "")
    changed = dict(HAS_MEANING.values())
    assert load_settings() == unset.model_copy(update=changed)


def test_a_blank_secret_is_still_refused(env: pytest.MonkeyPatch) -> None:
    env.setenv(REQUIRED, "")
    with pytest.raises(ConfigError, match=REQUIRED):
        load_settings()


def test_the_collectors_and_offline_commands_read_blanks_the_same_way(
    env: pytest.MonkeyPatch,
) -> None:
    """同一份变量文件三处都读：不能主配置当成没设、采集器却拒绝启动。"""
    unset = CollectorSettings(), ToolSettings()
    for name in CollectorSettings.model_fields:
        env.setenv(f"SQUEEZE_{name.upper()}", "")
    env.setenv("SQUEEZE_DB_URL", "")
    env.setenv("SQUEEZE_RULES_PATH", "")
    assert (CollectorSettings(), ToolSettings()) == unset
