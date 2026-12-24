"""端到端测试用的后台：真实装配的管理应用 + 公开应用，灌入契约样例块。

数据全在临时目录，退出时删除；密钥现场随机生成，只监听回环地址。
管理口令与端口由 playwright.config.ts 经环境变量传入。
"""

from __future__ import annotations

import asyncio
import os
import secrets
import signal
import sys
import tempfile
from pathlib import Path

import uvicorn
from pydantic import SecretStr

from common.logging import get_logger
from contract import BLOCK_SPECS, parse_envelope
from relay.admin import build
from relay.blocks import StoredBlock
from relay.config import Settings
from relay.opsalert.runner import build as build_ops
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.serve import run_servers
from relay.testing import fixture_bytes

_log = get_logger("e2e.admin_stack")
_HOST = "127.0.0.1"
# 比默认策略更严（不许内联样式），与生产反代的策略一致：顺带验证构建产物用不着内联样式。
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def _settings(work_dir: Path) -> Settings:
    return Settings(
        db_url=f"sqlite:///{work_dir / 'relay.db'}",
        archive_db_url=f"sqlite:///{work_dir / 'archive.db'}",
        data_dir=work_dir / "data",
        code_pepper=SecretStr(secrets.token_hex(32)),
        ingest_secret=SecretStr(secrets.token_hex(32)),
        code_prefix="E2E",
        cookie_secure=False,
        csp=_CSP,
        admin_token=SecretStr(os.environ["E2E_ADMIN_TOKEN"]),
        admin_static_dir=Path(os.environ["E2E_ADMIN_STATIC"]),
    )


def _seed(runtime: Runtime) -> None:
    now_ms = runtime.clock.now_ms()
    for name in BLOCK_SPECS:
        envelope = parse_envelope(name, fixture_bytes(name))
        runtime.blocks.put(StoredBlock.from_envelope(envelope, now_ms))


def _server(app: object, port: int) -> uvicorn.Server:
    config = uvicorn.Config(
        app,  # type: ignore[arg-type]
        host=_HOST,
        port=port,
        proxy_headers=False,
        server_header=False,
        lifespan="off",
        log_config=None,
        timeout_graceful_shutdown=2,
    )
    return uvicorn.Server(config)


def main() -> None:
    # uvicorn 优雅退出后会把信号再抛一次；转成正常退出，临时目录才清得掉。
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    admin_port, public_port = (int(os.environ[k]) for k in ("E2E_ADMIN_PORT", "E2E_PUBLIC_PORT"))
    with tempfile.TemporaryDirectory(prefix="p4-admin-e2e-") as raw_dir:
        settings = _settings(Path(raw_dir))
        runtime = build_runtime(settings)
        _seed(runtime)
        handle = build(runtime, settings)
        ops = build_ops(runtime)  # 没有配置渠道：照常判断，只记日志，不会往外发消息
        _log.info("e2e_stack_starting", admin_port=admin_port, public_port=public_port)
        servers = (
            _server(handle.app, admin_port),
            _server(create_public_app(runtime), public_port),
        )
        try:
            asyncio.run(run_servers(servers))
        finally:
            if ops is not None:
                ops.close()
            handle.close()
            runtime.close()


if __name__ == "__main__":
    main()
