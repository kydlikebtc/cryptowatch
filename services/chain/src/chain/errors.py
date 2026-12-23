"""chain 服务各模块共用的异常。采集失败一律用 `netkit.CollectorError` 及其子类，不在这里另立。"""

from __future__ import annotations

from sentinelkit import RuleFileError

__all__ = ["ConfigError", "MarketDbError", "RuleFileError", "StorageError"]


class ConfigError(Exception):
    """环境变量缺失或取值非法。"""


class StorageError(Exception):
    """`chain.db` 读写失败；消息里写明操作与原因。"""


class MarketDbError(Exception):
    """只读市场库读取失败：文件打不开、版本或列不符、查询超时。"""
