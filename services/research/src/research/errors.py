"""研究命令的异常：命令行入口统一把 `ResearchError` 转成退出码 1。"""

from __future__ import annotations

__all__ = ["BackfillError", "ResearchError", "StorageError", "StudyError"]


class ResearchError(Exception):
    """可以预期的失败（取数、读写、数据不足等）；消息直接给操作者看，不许带密钥。"""


class StorageError(ResearchError):
    """研究库读写失败。"""


class BackfillError(ResearchError):
    """回补失败：来源返回限流 / 封禁类状态码、响应结构不对或重试用尽。"""


class StudyError(ResearchError):
    """研究无法进行：面板不存在、样本不足以切分，或未带开封参数却要读留出集。"""
