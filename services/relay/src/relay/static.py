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
_RESERVED_PREFIXES: Final = (API_PREFIX.strip("/"), "ingest")
_NOT_FOUND: Final = 404


class SpaStaticFiles(StaticFiles):
    """静态文件 + SPA 回退。

    - `/api/...` 与带扩展名的路径（资源文件）找不到就是 404，不回退。
    - index.html 一律 `no-cache`，保证发版后用户拿到新的入口文件。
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
        if _is_index(path, response):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _should_fall_back(path: str) -> bool:
    parts = PurePosixPath(path.replace(os.sep, "/")).parts
    if parts and parts[0] in _RESERVED_PREFIXES:
        return False
    return not PurePosixPath(path).suffix


def _is_index(path: str, response: Response) -> bool:
    media_type = response.headers.get("content-type", "")
    return media_type.startswith("text/html") or path.endswith(_INDEX)
