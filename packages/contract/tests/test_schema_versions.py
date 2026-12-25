"""版本号与结构一一对应：同一个 `schema_version` 发布之后，结构不得再变。

中继按「补全默认值后的内容」重算哈希来验块文件。同一版本号下加了键，旧块文件的哈希就对不上，升级重启时
会被当成损坏丢掉（2026-12-25 的 `liq_est-1.1` 就是这样）。所以把每个版本的结构哈希登记在
`schema_versions.json` 里，结构一变、版本号没升就失败。改说明文字不算结构变化。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Final

import pytest

from contract.export import build_schemas

REGISTRY: Final = Path(__file__).with_name("schema_versions.json")
_TEXT_KEYS: Final = frozenset({"title", "description", "$id"})


def _shape(node: Any) -> Any:
    """去掉说明文字。字段名也可能叫 `title`，那时它的值是一段结构而不是字符串，要留下。"""
    if isinstance(node, dict):
        return {
            key: _shape(value)
            for key, value in node.items()
            if not (key in _TEXT_KEYS and isinstance(value, str))
        }
    return [_shape(item) for item in node] if isinstance(node, list) else node


def _digest(schema: dict[str, Any]) -> str:
    text = json.dumps(_shape(schema), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _versions(schemas: dict[str, dict[str, Any]]) -> dict[str, str]:
    """版本号 → 结构哈希；版本号取自 `$id` 的第一段。"""
    return {schema["$id"].split("/")[0]: _digest(schema) for schema in schemas.values()}


def _registered() -> dict[str, str]:
    found: dict[str, str] = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return found


def test_published_version_keeps_its_shape() -> None:
    known = _registered()
    now = _versions(build_schemas())
    changed = sorted(v for v, digest in now.items() if known.get(v, digest) != digest)
    assert not changed, f"{changed} 的结构变了但版本号没升：升版本号，再登记新版本；别改旧的登记"
    missing = {v: digest for v, digest in now.items() if v not in known}
    assert not missing, f"新版本还没有登记，把它加进 {REGISTRY.name}：{json.dumps(missing)}"


def _liq_est() -> dict[str, Any]:
    schema = build_schemas()["liq_est.envelope.schema.json"]
    copied: dict[str, Any] = json.loads(json.dumps(schema))
    return copied


def test_text_changes_do_not_count() -> None:
    schema = _liq_est()
    before = _digest(schema)
    schema["$defs"]["SweptBand"]["description"] = "换一种说法"
    schema["$defs"]["SweptBand"]["properties"]["end_ms"]["title"] = "换个标题"
    assert _digest(schema) == before


@pytest.mark.parametrize("change", ["加键", "改默认值", "加名叫 title 的字段"])
def test_shape_changes_count(change: str) -> None:
    schema = _liq_est()
    before = _digest(schema)
    fields = schema["$defs"]["SweptBand"]["properties"]
    if change == "加键":
        fields["extra"] = {"type": "integer"}
    elif change == "改默认值":
        fields["end_ms"]["default"] = 0
    else:
        fields["title"] = {"type": "string"}
    assert _digest(schema) != before
