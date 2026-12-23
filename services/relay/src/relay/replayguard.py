"""写入口防重放：记住最近接受过的签名，同一个签名不能第二次改变块。

签名只绑定时间戳、块名与请求体，在 ±窗口内原样重发仍然验签通过。能看到内网明文流量的一方
可以在更新的块到达之后重放旧请求，把对外的块回退成旧内容——所以「已经用过的签名」要拒绝。
只在落盘成功后才记：失败的推送用同一个签名重试不受影响。
"""

from __future__ import annotations

__all__ = ["ReplayGuard"]


class ReplayGuard:
    """只在事件循环线程里使用。"""

    def __init__(self, *, ttl_ms: int, max_entries: int) -> None:
        if ttl_ms < 0 or max_entries <= 0:
            raise ValueError("ttl_ms 不能为负，max_entries 必须为正")
        self._ttl_ms = ttl_ms
        self._max = max_entries
        self._seen: dict[str, int] = {}  # 签名 -> 过期时刻；按插入顺序即按时间顺序

    def seen(self, signature: str, now_ms: int) -> bool:
        expires = self._seen.get(signature.lower())
        return expires is not None and expires >= now_ms

    def remember(self, signature: str, now_ms: int) -> None:
        """记下一个已接受的签名；顺手清掉过期的，超出容量时丢最旧的。"""
        alive = {sig: exp for sig, exp in self._seen.items() if exp >= now_ms}
        alive[signature.lower()] = now_ms + self._ttl_ms
        overflow = len(alive) - self._max
        if overflow > 0:
            alive = dict(list(alive.items())[overflow:])
        self._seen = alive

    def __len__(self) -> int:
        return len(self._seen)
