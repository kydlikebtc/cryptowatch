"""块存储：内存里放最新一份信封字节，落盘用「临时文件 + rename」保证原子。

公开应用与写入口共享同一个 `BlockStore` 实例。读路径不加锁：内部字典只会被整体替换。
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from common.logging import get_logger
from contract import BLOCK_SPECS, BlockEnvelope, ContractError, dump_envelope, parse_envelope

_log = get_logger(__name__)

BLOCKS_SUBDIR: Final = "blocks"


class BlockStoreError(Exception):
    """块无法落盘或块名非法（已记日志）。"""


@dataclass(frozen=True, slots=True)
class StoredBlock:
    name: str
    content_hash: str
    generated_ms: int
    body: bytes
    received_ms: int

    @property
    def etag(self) -> str:
        return f'"{self.content_hash}"'

    @classmethod
    def from_envelope(cls, envelope: BlockEnvelope[Any], received_ms: int) -> StoredBlock:
        """用已校验的信封构造；`body` 是整个信封的规范 JSON（对外原样下发）。"""
        return cls(
            name=envelope.block,
            content_hash=envelope.content_hash,
            generated_ms=envelope.generated_ms,
            body=dump_envelope(envelope),
            received_ms=received_ms,
        )


def _fsync_dir(directory: Path) -> None:
    """尽力把目录项刷盘（rename 的持久性）；不支持的平台忽略。"""
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    _fsync_dir(path.parent)


class BlockStore:
    def __init__(self, data_dir: Path) -> None:
        self._dir = Path(data_dir) / BLOCKS_SUBDIR
        self._blocks: MappingProxyType[str, StoredBlock] = MappingProxyType({})
        # 并发推送同一个块时，保证「磁盘上的」与「内存里的」是同一份。
        self._put_lock = threading.Lock()

    def _path(self, name: str) -> Path:
        return self._dir / f"{name}.json"

    def get(self, name: str) -> StoredBlock | None:
        return self._blocks.get(name)

    def snapshot(self) -> tuple[StoredBlock, ...]:
        """当前全部块，按块名排序。"""
        return tuple(self._blocks[name] for name in sorted(self._blocks))

    def put(self, block: StoredBlock) -> None:
        """先落盘、后换内存：落盘失败时内存与磁盘都保持旧值。

        Raises:
            BlockStoreError: 块名未注册，或写盘失败。
        """
        if block.name not in BLOCK_SPECS:
            raise BlockStoreError(f"未知的块: {block.name!r}")
        path = self._path(block.name)
        with self._put_lock:
            try:
                _atomic_write(path, block.body)
            except OSError as exc:
                _log.exception("block_persist_failed", block=block.name, path=str(path))
                raise BlockStoreError(f"块 {block.name!r} 落盘失败: {exc}") from exc
            self._blocks = MappingProxyType({**self._blocks, block.name: block})
        _log.debug(  # 正常收块由写入口合成一条 `ingest_accepted`
            "block_stored",
            block=block.name,
            content_hash=block.content_hash,
            generated_ms=block.generated_ms,
            bytes=len(block.body),
        )

    def load_from_disk(self, now_ms: int) -> tuple[str, ...]:
        """启动时加载；损坏或被改过的文件跳过并记日志，不阻止启动。返回加载成功的块名。"""
        loaded: dict[str, StoredBlock] = {}
        for name in sorted(BLOCK_SPECS):
            block = self._load_one(name, now_ms)
            if block is not None:
                loaded[name] = block
        self._blocks = MappingProxyType({**self._blocks, **loaded})
        _log.info("blocks_loaded", dir=str(self._dir), loaded=sorted(loaded))
        return tuple(sorted(loaded))

    def _load_one(self, name: str, now_ms: int) -> StoredBlock | None:
        path = self._path(name)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            _log.error("block_file_unreadable", block=name, path=str(path), error=str(exc))
            return None
        try:
            envelope = parse_envelope(name, raw)
        except ContractError as exc:
            _log.error("block_file_invalid", block=name, path=str(path), error=str(exc))
            return None
        return StoredBlock.from_envelope(envelope, now_ms)
