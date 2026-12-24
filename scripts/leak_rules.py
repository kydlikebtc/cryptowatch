"""推送前检查用的规则：哪些文件、哪些内容不能进公开仓库。

只写通用规则（各类密钥的格式、环境变量与数据库文件、只留在本机的文档、绝对家目录、个人邮箱）。
本机专用的词不能写在这里——写进来等于公开它们；放在被 git 忽略的本地文件里，由 `load_words` 读。

命中结果只带规则名与位置，**不带命中的原文**：钩子与 CI 的输出可能被贴出去，CI 日志本身就是公开的。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

__all__ = [
    "Finding",
    "RuleError",
    "Rules",
    "env_secrets",
    "load_words",
]

_PATH_RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("环境变量文件", re.compile(r"(^|/)[^/]*\.env(\.(?!example$)[^/]+)?$")),
    ("数据库文件", re.compile(r"\.(db|sqlite3?)(-(wal|shm|journal))?(\.gz)?$", re.I)),
    ("密钥文件", re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)$|\.(pem|p12|pfx|key)$", re.I)),
    ("只留在本机的调研文档", re.compile(r"^docs/0[12]-[^/]*\.md$")),
    ("运行时数据目录", re.compile(r"^data/")),
    ("日志文件", re.compile(r"\.log$", re.I)),
)

_MAIL_HOSTS: Final = (
    "gmail|googlemail|qq|foxmail|163|126|yeah|sina|sohu|outlook|hotmail|live|icloud|me|mac"
    "|proton|protonmail|yahoo"
)
_TEXT_RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("私钥", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY")),
    ("AWS 访问密钥", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub 令牌", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}|\bgithub_pat_[A-Za-z0-9_]{40}")),
    ("Slack 令牌", re.compile(r"\bxox[abeoprs]-[A-Za-z0-9-]{10}")),
    ("Google API 密钥", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("模型服务密钥", re.compile(r"\bsk-(?:[a-z]+-)*[A-Za-z0-9_-]{20}")),
    ("支付密钥", re.compile(r"\b[rs]k_live_[A-Za-z0-9]{16}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.")),
    ("Telegram 机器人令牌", re.compile(r"\b[0-9]{8,10}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    (
        "飞书机器人地址",
        re.compile(
            r"\bopen\.(?:feishu\.cn|larksuite\.com)/open-apis/bot/v2/hook/[0-9a-f]{8}-[0-9a-f-]{20}"
        ),
    ),
    (
        "企业微信机器人地址",
        re.compile(r"\bqyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[0-9a-f]{8}-[0-9a-f-]{20}"),
    ),
    # `openssl rand -hex 32` 生成的正是这种形状：名字像密钥、取值是一整串十六进制。
    (
        "写死的随机密钥",
        re.compile(
            r"(?:SECRET|TOKEN|PEPPER|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY)[A-Z0-9_]*"
            r"[\"']?\s*[:=]\s*[\"']?(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{32,}\b",
            re.I,
        ),
    ),
    # 占位写法（/Users/<你的名字>）与托管机器自己的目录不算。
    (
        "绝对家目录",
        re.compile(
            r"(?<![\w.])/(?:Users|home)/(?!(?:runner|Shared|user|you|app|node)\b)[A-Za-z0-9._-]+"
            r"|\b[A-Za-z]:\\{1,2}Users\\{1,2}(?!Public\b)[A-Za-z0-9._-]+"
        ),
    ),
    ("个人邮箱", re.compile(rf"[A-Za-z0-9._%+-]+@(?:{_MAIL_HOSTS})\.(?:com|cn|net|me)\b", re.I)),
)

_WORD_RULE: Final = "本机专用词"
_SECRET_NAME: Final = re.compile(
    r"SECRET|TOKEN|PEPPER|PASSWORD|API_KEY|WEBHOOK|CONTACT|HEARTBEAT|CHAT_ID|PROXY"
)
_ENV_LINE: Final = re.compile(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$")
_MIN_SECRET_CHARS: Final = 8
_PLACEHOLDER: Final = "CHANGE_ME"
_LOCAL_PROXY: Final = re.compile(r"(?:127\.0\.0\.1|localhost|host\.docker\.internal)")
"""代理指向本机的，模板与文档里本来就有同样的写法，不是秘密。"""


class RuleError(ValueError):
    """本地词表写错了；消息只指出行号，不带内容。"""


@dataclass(frozen=True, slots=True)
class Finding:
    """一处命中。`line` 为 0 表示命中的是文件本身，不是某一行。"""

    rule: str
    path: str
    line: int = 0


@dataclass(frozen=True, slots=True)
class Rules:
    """通用规则加上本机的词与密钥取值。

    Attributes:
        words: 本地词表编译出的模式。
        secrets: 环境变量名 → 取值；取值出现在任何文件里都算泄露。
    """

    words: tuple[re.Pattern[str], ...] = ()
    secrets: Mapping[str, str] | None = None

    def check_path(self, path: str) -> tuple[Finding, ...]:
        """只看路径就不该进仓库的文件。"""
        return tuple(Finding(rule, path) for rule, pat in _PATH_RULES if pat.search(path)) + tuple(
            Finding(_WORD_RULE, path) for word in self.words if word.search(path)
        )

    def check_text(self, path: str, text: str) -> tuple[Finding, ...]:
        """逐行匹配；同一行同一条规则只报一次。"""
        patterns = (*_TEXT_RULES, *((_WORD_RULE, word) for word in self.words))
        secrets = tuple((self.secrets or {}).items())
        found: dict[Finding, None] = {}
        for number, line in enumerate(text.split("\n"), 1):
            for rule, pat in patterns:
                if pat.search(line):
                    found[Finding(rule, path, number)] = None
            for name, value in secrets:
                if value in line:
                    found[Finding(f"本机 {name} 的取值", path, number)] = None
        return tuple(found)


def load_words(text: str) -> tuple[re.Pattern[str], ...]:
    """解析本地词表：每行一个词，不分大小写；`re:` 开头的按正则；空行与 `#` 开头的行忽略。

    Raises:
        RuleError: 正则写错了，或能匹配空串（会把每一行都报出来）。
    """
    words: list[re.Pattern[str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        source = line[3:].strip() if line.startswith("re:") else re.escape(line)
        try:
            pattern = re.compile(source, re.I)
        except re.error as exc:
            raise RuleError(f"第 {number} 行的正则不合法") from exc
        if pattern.search(""):
            raise RuleError(f"第 {number} 行能匹配空串")
        words.append(pattern)
    return tuple(words)


def env_secrets(texts: Iterable[str]) -> dict[str, str]:
    """从本机的环境变量文件里取出密钥类变量的取值；占位值与太短的不算。"""
    found: dict[str, str] = {}
    for text in texts:
        for line in text.splitlines():
            match = _ENV_LINE.match(line)
            if match is None or _SECRET_NAME.search(match[1]) is None:
                continue
            value = match[2].strip().strip("\"'")
            if len(value) < _MIN_SECRET_CHARS or value.upper().startswith(_PLACEHOLDER):
                continue
            if match[1].endswith("PROXY") and _LOCAL_PROXY.search(value):
                continue
            found[match[1]] = value
    return found
