"""契约层异常。"""

from __future__ import annotations


class ContractError(Exception):
    """契约层所有异常的基类。"""


class UnknownBlockError(ContractError):
    """块名不在注册表里。"""

    def __init__(self, block: str, known: tuple[str, ...]) -> None:
        super().__init__(f"未知的块: {block!r}（已知: {', '.join(known)}）")
        self.block = block
        self.known = known


class EnvelopeValidationError(ContractError):
    """信封不是合法 JSON，或不符合契约模型。"""


class ContentHashMismatchError(ContractError):
    """信封自带的 content_hash 与按 payload 重算的不一致。"""

    def __init__(self, block: str, expected: str, actual: str) -> None:
        super().__init__(f"块 {block!r} 的 content_hash 不匹配: 重算 {expected}，信封 {actual}")
        self.block = block
        self.expected = expected
        self.actual = actual
