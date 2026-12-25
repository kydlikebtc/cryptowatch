"""地址画像与标签（规格 5.6）。**自定基线 · 实验规则**：门槛在 `profiles_v1.json`，待用户确认。"""

from chain.profile.compaction import Folded, fold_market_makers
from chain.profile.folding import fold_hours
from chain.profile.rounds import (
    FOLLOWED_TAGS,
    Round,
    build_profile,
    build_profile_from,
    classify,
    is_perp_fill,
    is_whale,
    select_targets,
    split_rounds,
)
from chain.profile.service import ProfileService

__all__ = [
    "FOLLOWED_TAGS",
    "Folded",
    "ProfileService",
    "Round",
    "build_profile",
    "build_profile_from",
    "classify",
    "fold_hours",
    "fold_market_makers",
    "is_perp_fill",
    "is_whale",
    "select_targets",
    "split_rounds",
]
