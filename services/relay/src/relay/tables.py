"""表定义（规格 5.3）。时间列是 UTC 毫秒整数。

改这里的结构要同时在 `relay.migrate` 加一步；新列一律放在类的最后，并且可空或带数据库端默认值。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class CodeRow(Base):
    __tablename__ = "subscription_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_devices: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_id: Mapped[int] = mapped_column(
        ForeignKey("subscription_codes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_seen_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)


class AuditRow(Base):
    __tablename__ = "login_audit"
    # 按来源找近期成功的登录（`relay.knownnets`）：被刷登录时失败的行可能上百万，不能扫过去。
    __table_args__ = (Index("ix_login_audit_result_at_ip", "result", "at", "ip"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_id: Mapped[int | None] = mapped_column(
        ForeignKey("subscription_codes.id", ondelete="SET NULL"), nullable=True
    )
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    user_agent: Mapped[str] = mapped_column(String(300), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 这次登录建的会话。会话删掉后编号留着，所以不设外键。
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 这次登录挤下线几台。默认值也放在数据库端：旧版本的写入语句不带这一列。
    evicted: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
