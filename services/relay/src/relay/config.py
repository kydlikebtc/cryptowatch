"""中继配置：全部来自 `RELAY_*` 环境变量（规格第 8 节）。

密钥类变量（`RELAY_CODE_PEPPER`、`RELAY_INGEST_SECRET`）没有默认值；缺失、为空、
仍是 `.env.example` 的占位值（`CHANGE_ME…`）或不足 32 个字符时启动即报错。
管理 CLI 只需要 `AdminSettings`（数据库 + 订阅码相关），不要求写入口密钥。
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import BeforeValidator, Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from common.logging import get_logger
from relay.models import EvictionPolicy

_log = get_logger(__name__)

ENV_PREFIX: Final = "RELAY_"
CODE_PREFIX_PATTERN: Final = re.compile(r"^[A-Z0-9]{1,12}$")
_MIN_SECRET_CHARS: Final = 32
_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_DEFAULT_CSP: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


class ConfigError(Exception):
    """配置缺失或非法；消息里只有变量名与原因，不含任何取值。"""


def _split_comma(value: Any) -> Any:
    if isinstance(value, str):
        return tuple(item.strip() for item in value.split(",") if item.strip())
    return value


def _check_networks(items: tuple[str, ...]) -> tuple[str, ...]:
    for item in items:
        try:
            ipaddress.ip_network(item, strict=False)
        except ValueError as exc:
            raise ValueError(f"不是合法的 IP 或网段: {item!r}") from exc
    return items


def _check_secret(value: SecretStr) -> SecretStr:
    """密钥不能为空、不能是 .env.example 的占位值、不能太短。错误消息里不带取值。

    占位值是公开的：拿它当写入口密钥等于谁都能伪造块，当 pepper 等于订阅码可被离线穷举。
    """
    raw = value.get_secret_value().strip()
    if not raw:
        raise ValueError("不能为空")
    if raw.upper().startswith(_PLACEHOLDER_PREFIX):
        raise ValueError("仍是 .env.example 里的占位值，请用 openssl rand -hex 32 生成")
    if len(raw) < _MIN_SECRET_CHARS:
        raise ValueError(f"太短（至少 {_MIN_SECRET_CHARS} 个字符），请用 openssl rand -hex 32 生成")
    return value


NetworkList = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_split_comma)]
Port = Annotated[int, Field(ge=1, le=65535)]
PositiveInt = Annotated[int, Field(gt=0)]


class AdminSettings(BaseSettings):
    """管理 CLI 与服务共用的部分。"""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX, frozen=True, extra="ignore", env_ignore_empty=True
    )

    db_url: str = "sqlite:///data/relay.db"
    code_pepper: SecretStr = Field(description="订阅码哈希用的 pepper；换掉它等于作废全部订阅码")
    code_prefix: str = "DESK"

    @field_validator("code_pepper", mode="after")
    @classmethod
    def _pepper_is_strong(cls, value: SecretStr) -> SecretStr:
        return _check_secret(value)

    @field_validator("code_prefix", mode="before")
    @classmethod
    def _normalize_prefix(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        upper = value.strip().upper()
        if not CODE_PREFIX_PATTERN.fullmatch(upper):
            raise ValueError("只能是 1-12 位字母或数字")
        return upper


class Settings(AdminSettings):
    """`python -m relay serve` 的完整配置。"""

    data_dir: Path = Path("data")
    ingest_secret: SecretStr = Field(description="写入口 HMAC 共享密钥，与发布器一致")
    ingest_allow_ips: NetworkList = ()
    cookie_secure: bool = True
    cookie_max_age_s: PositiveInt = 180 * 86_400
    eviction_policy: EvictionPolicy = EvictionPolicy.LEAST_RECENTLY_ACTIVE
    trusted_proxies: NetworkList = ()
    static_dir: Path | None = None
    public_host: str = "0.0.0.0"  # noqa: S104  公开应用就是要对外监听；前面由 Caddy 反代
    public_port: Port = 8080
    ingest_host: str = "127.0.0.1"
    ingest_port: Port = 8081

    # 以下是规格里写了默认值的阈值，全部可用同名环境变量覆盖。
    login_ip_limit: PositiveInt = 10
    login_global_limit: PositiveInt = 300
    login_window_s: PositiveInt = 600
    login_max_body_bytes: PositiveInt = 4096
    max_code_chars: PositiveInt = 64
    last_seen_throttle_s: Annotated[int, Field(ge=0)] = 30
    ingest_window_s: Annotated[int, Field(ge=0)] = 60
    ingest_max_body_bytes: PositiveInt = 5 * 1024 * 1024
    sse_ping_s: Annotated[float, Field(gt=0)] = 20
    sse_queue_size: PositiveInt = 32
    sse_max_subscribers: PositiveInt = 2000
    sse_max_per_session: PositiveInt = Field(
        default=4, description="同一会话最多同时开几条事件流（多标签页），防止一个会话占满全部名额"
    )
    audit_retention_days: PositiveInt = Field(default=30, description="login_audit 保留天数")
    audit_prune_interval_s: PositiveInt = Field(default=3600, description="审计清理的最小间隔")
    audit_rate_limited_max_ips: PositiveInt = Field(
        default=100, description="一个限速窗口内最多为多少个 IP 各写一条 rate_limited 审计"
    )
    ingest_replay_cache_size: PositiveInt = Field(
        default=1024, description="写入口记住多少个已接受的签名用于防重放"
    )
    ingest_price_replay_cache_size: PositiveInt = Field(
        default=1024,
        description="实时价写入口记住多少个已接受的签名；按时间窗清理，这个数只是硬上限",
    )
    price_max_body_bytes: PositiveInt = Field(default=1024, description="实时价请求体上限")
    price_max_symbols: PositiveInt = Field(
        default=16, description="内存里最多保存多少个标的的最新价（每个订阅者的待发槽位同此上限）"
    )
    price_log_interval_s: PositiveInt = Field(
        default=60, description="实时价写入口汇总日志的最小间隔（逐条只记 debug）"
    )
    client_ip_warning_interval_s: PositiveInt = Field(
        default=300, description="「代理没有透传真实客户端 IP」告警的最小间隔"
    )
    hsts_max_age_s: Annotated[int, Field(ge=0)] = 31_536_000
    csp: str = _DEFAULT_CSP

    @field_validator("ingest_secret", mode="after")
    @classmethod
    def _ingest_secret_is_strong(cls, value: SecretStr) -> SecretStr:
        return _check_secret(value)

    @field_validator("ingest_allow_ips", "trusted_proxies", mode="after")
    @classmethod
    def _networks_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_networks(value)


def _describe(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        name = ENV_PREFIX + "_".join(str(p) for p in error["loc"]).upper()
        reason = "未设置" if error["type"] == "missing" else error["msg"]
        parts.append(f"{name}（{reason}）")
    return "配置错误: " + "；".join(parts)


def load_settings() -> Settings:
    """从环境变量读取完整配置。

    Raises:
        ConfigError: 必填变量缺失或取值非法。
    """
    try:
        settings = Settings()  # 必填项由环境变量提供
    except ValidationError as exc:
        raise ConfigError(_describe(exc)) from exc
    return settings


def load_admin_settings() -> AdminSettings:
    """从环境变量读取管理 CLI 需要的配置。

    Raises:
        ConfigError: 必填变量缺失或取值非法。
    """
    try:
        settings = AdminSettings()
    except ValidationError as exc:
        raise ConfigError(_describe(exc)) from exc
    return settings
