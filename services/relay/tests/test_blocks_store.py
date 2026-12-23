"""块存储：原子落盘、失败不污染内存、启动加载。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from contract import dump_envelope, parse_envelope
from relay.blocks import BlockStore, BlockStoreError, StoredBlock
from relay.testing import fixture_bytes


def _stored(name: str = "core", received_ms: int = 1) -> StoredBlock:
    return StoredBlock.from_envelope(parse_envelope(name, fixture_bytes(name)), received_ms)


def test_from_envelope_uses_canonical_bytes() -> None:
    env = parse_envelope("core", fixture_bytes("core"))
    stored = StoredBlock.from_envelope(env, 42)
    assert stored.body == dump_envelope(env)
    assert stored.etag == f'"{env.content_hash}"'
    assert (stored.name, stored.generated_ms, stored.received_ms) == ("core", env.generated_ms, 42)


def test_put_get_and_snapshot(tmp_path: Path) -> None:
    store = BlockStore(tmp_path)
    assert store.get("core") is None
    assert store.snapshot() == ()
    core, squeeze = _stored("core"), _stored("squeeze")
    store.put(squeeze)
    store.put(core)
    assert store.get("core") == core
    assert [b.name for b in store.snapshot()] == ["core", "squeeze"]
    assert (tmp_path / "blocks" / "core.json").read_bytes() == core.body


def test_put_rejects_unknown_block(tmp_path: Path) -> None:
    bad = StoredBlock(
        name="../evil", content_hash="0" * 64, generated_ms=1, body=b"{}", received_ms=1
    )
    with pytest.raises(BlockStoreError, match="未知"):
        BlockStore(tmp_path).put(bad)
    assert not (tmp_path / "evil.json").exists()


def test_failed_write_keeps_previous_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = BlockStore(tmp_path)
    original = _stored(received_ms=1)
    store.put(original)

    def boom(src: object, dst: object) -> None:
        raise OSError("磁盘满了")

    monkeypatch.setattr(os, "replace", boom)
    newer = StoredBlock(
        name="core", content_hash="1" * 64, generated_ms=2, body=b'{"x":1}', received_ms=2
    )
    with pytest.raises(BlockStoreError, match="落盘失败"):
        store.put(newer)
    assert store.get("core") == original
    blocks_dir = tmp_path / "blocks"
    assert (blocks_dir / "core.json").read_bytes() == original.body
    assert [p.name for p in blocks_dir.iterdir()] == ["core.json"]


def test_load_from_disk(tmp_path: Path) -> None:
    BlockStore(tmp_path).put(_stored("core"))
    fresh = BlockStore(tmp_path)
    assert fresh.get("core") is None
    assert fresh.load_from_disk(now_ms=99) == ("core",)
    loaded = fresh.get("core")
    assert loaded is not None
    assert loaded.body == _stored("core").body
    assert loaded.received_ms == 99


def test_load_from_missing_dir_is_empty(tmp_path: Path) -> None:
    assert BlockStore(tmp_path / "nope").load_from_disk(now_ms=1) == ()


def test_load_skips_tampered_file(tmp_path: Path) -> None:
    store = BlockStore(tmp_path)
    store.put(_stored("core"))
    path = tmp_path / "blocks" / "core.json"
    path.write_bytes(path.read_bytes().replace(b"binance.rest", b"binance.fake"))
    assert BlockStore(tmp_path).load_from_disk(now_ms=1) == ()


def test_load_skips_unreadable_file(tmp_path: Path) -> None:
    (tmp_path / "blocks" / "core.json").mkdir(parents=True)  # 是目录而不是文件
    assert BlockStore(tmp_path).load_from_disk(now_ms=1) == ()
