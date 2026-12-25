"""中继配置：全部来自 `RELAY_*` 环境变量（P0 规格第 8 节、P4 规格第 14 节、P6 规格第 1.10 节）。

密钥类变量（`RELAY_CODE_PEPPER`、`RELAY_INGEST_SECRET`）没有默认值；缺失、为空、
仍是 `.env.example` 的占位值（`CHANGE_ME…`）或不足 32 个字符时启动即报错。
管理 CLI 只需要 `AdminSettings`（数据库 + 订阅码相关），不要求写入口密钥。
`RELAY_ADMIN_TOKEN`（管理后台口令）可以不设，设了就按同样的标准检查。
运维告警的 `RELAY_OPS_*` 定义在 `relay.opsalert.settings`，全部可以不设。
"""

from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import (
    BeforeValidator,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from common.logging import get_logger
from relay.models import EvictionPolicy
from relay.opsalert.settings import OpsSettings

_log = get_logger(__name__)

ENV_PREFIX: Final = "RELAY_"
CODE_PREFIX_PATTERN: Final = re.compile(r"^[A-Z0-9]{1,12}$")
_MIN_SECRET_CHARS: Final = 32
_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_ADMIN_TOKEN_ENV: Final = f"{ENV_PREFIX}ADMIN_TOKEN"
_BLOCK_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SECONDS_PATTERN: Final = re.compile(r"^[0-9]{1,9}$")
# 归档分档必须一档比一档疏：后一项不能小于前一项。
_ARCHIVE_FLOORS: Final = {
    "archive_mid_days": "archive_full_days",
    "archive_max_days": "archive_mid_days",
    "archive_coarse_step_s": "archive_mid_step_s",
}
_DEFAULT_CSP: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; worker-src 'self'; "
    "manifest-src 'self'; object-src 'none'; "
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


def _check_block_names(names: tuple[str, ...]) -> tuple[str, ...]:
    """只查格式、不查契约注册表：可以先为还没上线的块配好归档规则。"""
    for name in names:
        if not _BLOCK_NAME_PATTERN.fullmatch(name):
            raise ValueError(f"不是合法的块名: {name!r}")
    if len(set(names)) != len(names):
        raise ValueError("有重复的块名")
    return names


def _split_steps(value: Any) -> Any:
    """`panorama=300,market=60` → `(("panorama", 300), ("market", 60))`。"""
    if not isinstance(value, str):
        return value
    pairs: tuple[tuple[str, int], ...] = ()
    for item in _split_comma(value):
        name, _, step = (part.strip() for part in item.partition("="))
        if not _SECONDS_PATTERN.fullmatch(step):
            raise ValueError(f"格式应为「块名=秒数」: {item!r}")
        pairs = (*pairs, (name, int(step)))
    return pairs


NetworkList = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_split_comma)]
BlockNames = Annotated[tuple[str, ...], NoDecode, BeforeValidator(_split_comma)]
BlockSteps = Annotated[tuple[tuple[str, int], ...], NoDecode, BeforeValidator(_split_steps)]
Port = Annotated[int, Field(ge=1, le=65535)]
PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]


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


class Settings(OpsSettings, AdminSettings):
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
    login_reserved_limit: NonNegativeInt = Field(
        default=60,
        description=(
            "全局名额用满后，另外留给近期成功登录过的来源的名额，窗口同 `RELAY_LOGIN_WINDOW_S`；"
            "按 IP 的上限照旧生效；0 = 不预留"
        ),
    )
    login_window_s: PositiveInt = 600
    login_max_body_bytes: PositiveInt = 4096
    max_code_chars: PositiveInt = 64
    last_seen_throttle_s: NonNegativeInt = 30
    ingest_window_s: NonNegativeInt = 60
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
    ingest_access_log: bool = Field(
        default=False,
        description="写入口的成功请求是否也打访问日志；失败的请求不受它影响，一律照打",
    )
    blocks_access_log: bool = Field(
        default=False,
        description="读块成功（200 与 304）是否也打访问日志；失败的请求不受它影响，一律照打",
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
    hsts_max_age_s: NonNegativeInt = 31_536_000
    csp: str = _DEFAULT_CSP

    # 管理后台（P4 规格第 10 节）：`admin_token` 不设就不启动管理应用。
    admin_token: SecretStr | None = Field(default=None, description="管理口令")
    admin_host: str = "127.0.0.1"
    admin_port: Port = 8082
    admin_static_dir: Path | None = None
    admin_session_ttl_s: PositiveInt = 43_200
    admin_allow_ips: NetworkList = Field(default=(), description="空 = 只接受回环来源")

    # 块归档与抽稀（P4 规格第 11 节）。
    archive_enabled: bool = True
    archive_db_url: str = "sqlite:///data/relay_archive.db"
    archive_blocks: BlockNames = Field(default=(), description="只归档这些块；空 = 全部")
    archive_step_overrides: BlockSteps = Field(
        default=(("panorama", 300),),
        description="（块名, 秒）：全留档里这个块最密多久存一份；用 dict() 转成映射再查",
    )
    archive_max_body_bytes: PositiveInt = Field(
        default=1024 * 1024, description="单块信封超过这个体积就不归档"
    )
    archive_full_days: PositiveInt = 7
    archive_mid_days: PositiveInt = 30
    archive_mid_step_s: PositiveInt = 300
    archive_coarse_step_s: PositiveInt = 3600
    archive_max_days: PositiveInt = 365

    # 快照回放接口（P4 规格第 11 节）。
    history_enabled: bool = True
    history_max_days: PositiveInt = Field(default=30, description="订阅用户可回看的天数")
    # 终端页换一次时刻最多取十几块：约够每秒走一格、一直走下去。
    history_rate_per_min: PositiveInt = Field(default=600, description="每个会话每分钟的请求上限")

    @field_validator("ingest_secret", mode="after")
    @classmethod
    def _ingest_secret_is_strong(cls, value: SecretStr) -> SecretStr:
        return _check_secret(value)

    @field_validator("admin_token", mode="after")
    @classmethod
    def _admin_token_is_strong(cls, value: SecretStr | None) -> SecretStr | None:
        return None if value is None else _check_secret(value)

    @field_validator("ingest_allow_ips", "trusted_proxies", "admin_allow_ips", mode="after")
    @classmethod
    def _networks_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_networks(value)

    @field_validator("archive_db_url", mode="after")
    @classmethod
    def _archive_db_is_separate(cls, value: str, info: ValidationInfo) -> str:
        if value == info.data.get("db_url"):
            raise ValueError("不能与 RELAY_DB_URL 相同：归档库体量大、可丢失，要和登录库分开")
        return value

    @field_validator("archive_blocks", mode="after")
    @classmethod
    def _archive_blocks_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_block_names(value)

    @field_validator("archive_step_overrides", mode="after")
    @classmethod
    def _archive_steps_valid(
        cls, value: tuple[tuple[str, int], ...]
    ) -> tuple[tuple[str, int], ...]:
        _check_block_names(tuple(name for name, _ in value))
        if any(step <= 0 for _, step in value):
            raise ValueError("秒数必须大于 0")
        return value

    @field_validator("archive_mid_days", "archive_max_days", "archive_coarse_step_s", mode="after")
    @classmethod
    def _archive_tiers_ordered(cls, value: int, info: ValidationInfo) -> int:
        floor_field = _ARCHIVE_FLOORS[str(info.field_name)]
        floor = info.data.get(floor_field)
        if floor is not None and value < floor:
            raise ValueError(f"不能小于 {ENV_PREFIX}{floor_field.upper()}（{floor}）")
        return value


def _reject_empty_admin_token() -> None:
    """`env_ignore_empty` 会把空串当成没设置；管理口令例外。

    写了变量却是空的，多半是漏填：要报错，不能悄悄不启用管理后台。
    """
    if any(k.upper() == _ADMIN_TOKEN_ENV and v == "" for k, v in os.environ.items()):
        raise ConfigError(f"配置错误: {_ADMIN_TOKEN_ENV}（不能为空；不启用管理后台就不要设置它）")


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
    _reject_empty_admin_token()
    _log.info(
        "config_loaded",
        login_ip_limit=settings.login_ip_limit,
        login_global_limit=settings.login_global_limit,
        login_reserved_limit=settings.login_reserved_limit,
        login_window_s=settings.login_window_s,
        ingest_access_log=settings.ingest_access_log,
        blocks_access_log=settings.blocks_access_log,
        archive_enabled=settings.archive_enabled,
    )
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


def load_ops_settings() -> OpsSettings:
    """只读取运维告警的配置：`admin ops-test` 不需要数据库与任何必填密钥。

    Raises:
        ConfigError: 取值非法，或成对的变量只设了一个。
    """
    try:
        return OpsSettings()
    except ValidationError as exc:
        raise ConfigError(_describe(exc)) from exc
