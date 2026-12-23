"""管理后台自己的两张表。与登录库同一个文件，但用独立的 metadata：不改既有表，由后台启动时建。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = ["AdminAuditRow", "AdminBase", "RuleVersionRow"]


class AdminBase(DeclarativeBase):
    pass


class AdminAuditRow(AdminBase):
    """管理操作审计：每个改动类操作一行，另含登录与退出。不自动清理。"""

    __tablename__ = "admin_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    target: Mapped[str] = mapped_column(String(64), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)


class RuleVersionRow(AdminBase):
    """某个块的某个版本字段出现过的每个取值，以及它的首次 / 最近出现时刻（UTC 毫秒）。"""

    __tablename__ = "rule_versions_seen"

    block: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[str] = mapped_column(String(200), primary_key=True)
    first_seen_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_seen_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
