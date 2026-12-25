"""托管前端构建产物（`RELAY_STATIC_DIR`），未知路径回退到 index.html 交给前端路由。"""

from __future__ import annotations

import os
from pathlib import PurePosixPath
from typing import Final

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from relay.httpkit import API_PREFIX

_INDEX: Final = "index.html"
# 只有这个目录下的文件名带内容哈希：内容变了文件名就变，浏览器缓存多久都不会用错。
_HASHED_DIR: Final = "assets"
_RESERVED_PREFIXES: Final = (API_PREFIX.strip("/"), "ingest")
_NOT_FOUND: Final = 404


class SpaStaticFiles(StaticFiles):
    """静态文件 + SPA 回退。

    - `/api/...` 与带扩展名的路径（资源文件）找不到就是 404，不回退。
    - 除了带内容哈希的 `assets/`，其余（index.html、通知用的 sw.js、清单、图标）一律 `no-cache`，
      每次都回源校验：保证发版后用户拿到新的入口文件与新的 sw.js。
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        super().__init__(directory=directory, html=True, check_dir=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != _NOT_FOUND or not _should_fall_back(path):
                raise
            response = await super().get_response(_INDEX, scope)
        if _must_revalidate(path, response):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _parts(path: str) -> tuple[str, ...]:
    return PurePosixPath(path.replace(os.sep, "/")).parts


def _should_fall_back(path: str) -> bool:
    parts = _parts(path)
    if parts and parts[0] in _RESERVED_PREFIXES:
        return False
    return not PurePosixPath(path).suffix


def _must_revalidate(path: str, response: Response) -> bool:
    # 回退到 index.html 的地址可能长得像 assets/ 下的路径，所以还要看内容类型。
    is_page = response.headers.get("content-type", "").startswith("text/html")
    return is_page or _parts(path)[:1] != (_HASHED_DIR,)
