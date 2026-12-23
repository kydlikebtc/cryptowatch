"""阶段判定：顺序与边界。"""

import pytest

from contract import SqueezeRules, StageCode
from squeeze.stage import decide_stage, stage_meta


@pytest.mark.parametrize(
    ("chg", "score", "max_3d", "dd_7d", "expected"),
    [
        (40.0, 0, None, None, "PUMPING"),
        (45.0, 100, 80.0, -20.0, "PUMPING"),
        (39.99, 52, None, None, "IGNITE"),
        (12.0, 52, None, None, "IGNITE"),
        (12.0, 51, None, None, "WATCH"),
        (39.99, 51, 80.0, -20.0, "WATCH"),
        (11.99, 56, None, None, "STEALTH"),
        (-10.0, 56, None, None, "STEALTH"),
        (5.0, 60, 80.0, -20.0, "STEALTH"),
        (-10.01, 56, None, None, "WATCH"),
        (11.99, 55, None, None, "WATCH"),
        (11.99, 55, 60.0, -15.0, "WASHOUT"),
        (-30.0, 90, 60.0, -20.0, "WASHOUT"),
        (0.0, 0, 59.99, -15.0, "WATCH"),
        (0.0, 0, 60.0, -14.99, "WATCH"),
        (0.0, 0, 60.0, None, "WATCH"),
        (0.0, 0, None, -30.0, "WATCH"),
        (0.0, 0, None, None, "WATCH"),
    ],
)
def test_decide_stage(
    rules: SqueezeRules,
    chg: float,
    score: int,
    max_3d: float | None,
    dd_7d: float | None,
    expected: StageCode,
) -> None:
    stage = decide_stage(
        chg_24h_pct=chg,
        score=score,
        max_3d_30d_pct=max_3d,
        dd_7d_pct=dd_7d,
        thresholds=rules.stage_thresholds,
    )
    assert stage == expected


def test_stage_meta_lookup(rules: SqueezeRules) -> None:
    assert stage_meta("STEALTH", rules).label == "隐蔽蓄力"
    broken = rules.model_copy(update={"stages": rules.stages[:1]})
    with pytest.raises(KeyError):
        stage_meta("WATCH", broken)
