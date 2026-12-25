"""环境变量的「留空」：写了名字、没写值，等同于没有设置。

`ops/.env` 与各服务的变量文件里，`FOO=` 多半是「先占个位」，不该让服务拒绝启动，也不该被当成 0。
少数变量的空值另有含义（例如归档库地址留空 = 不归档），由各服务自己列出来，照旧原样传进去。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Protocol

__all__ = ["EnvSource", "blank_is_unset"]


class EnvSource(Protocol):
    """`pydantic_settings.EnvSettingsSource` 里用到的那一个属性；公共包因此不必依赖它。"""

    env_vars: Mapping[str, str | None]


def blank_is_unset[S: EnvSource](source: S, *, keep: Collection[str] = ()) -> S:
    """去掉来源里取值为空（含只有空白）的变量，返回同一个来源对象。

    在解析之前去掉，而不是在字段校验里换成默认值：元组、字典这类字段的空串在解析 JSON 时就会报错，
    到不了校验那一步。

    Args:
        source: 刚建好、还没有交给配置类使用的环境变量来源。
        keep: 空值另有含义的变量名，不分大小写；它们的空串照旧保留。
    """
    kept = frozenset(name.lower() for name in keep)
    source.env_vars = {
        name: value
        for name, value in source.env_vars.items()
        if value is None or value.strip() or name.lower() in kept
    }
    return source
