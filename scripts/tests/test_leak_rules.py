"""推送前检查的规则：该拦的拦得住，仓库里正常的写法不误报。

样本都是现场拼出来的假值：写成完整的字面量，这个文件自己就过不了检查。
"""

from __future__ import annotations

import pytest

from leak_rules import Finding, RuleError, Rules, env_secrets, load_words

HEX32 = "0123456789abcdef" * 2
UUID_TAIL = "0a1b2c3d-" + "0000-4000-8000-000000000000"

SECRETS = {
    "私钥": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "AWS 访问密钥": "AKIA" + "ABCDEFGH12345678",
    "GitHub 令牌": "ghp_" + "a1B2" * 9,
    "Slack 令牌": "xoxb-" + "1234567890-abc",
    "Google API 密钥": "AIza" + "x" * 35,
    "模型服务密钥": "sk-" + "ant-api03-" + "a1B2c3D4e5F6g7H8i9J0",
    "支付密钥": "sk_live_" + "a1B2c3D4e5F6g7H8",
    "JWT": "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + ".sig",
    "Telegram 机器人令牌": "123456789:" + "A" * 35,
    "飞书机器人地址": "https://open.feishu.cn" + "/open-apis/bot/v2/hook/" + UUID_TAIL,
    "企业微信机器人地址": "https://qyapi.weixin.qq.com" + "/cgi-bin/webhook/send?key=" + UUID_TAIL,
    "写死的随机密钥": "RELAY_INGEST_SECRET=" + HEX32,
    "绝对家目录": "/Users/" + "somebody/project",
    "个人邮箱": "somebody" + "@" + "gmail.com",
}


@pytest.mark.parametrize("rule", SECRETS)
def test_each_kind_of_secret_is_caught(rule: str) -> None:
    found = Rules().check_text("a.py", f"第一行\nx = '{SECRETS[rule]}'\n")
    assert Finding(rule, "a.py", 2) in found


@pytest.mark.parametrize(
    "line",
    [
        'admin_token: "' + HEX32 + '"',
        "export API_KEY='" + HEX32 + "'",
        "/home/" + "somebody/.ssh",
        "C:" + "\\Users\\" + "somebody\\x",
        "SOMEBODY" + "@" + "QQ.COM",
    ],
)
def test_other_spellings_are_caught(line: str) -> None:
    assert Rules().check_text("a", line)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "RELAY_CODE_PEPPER=CHANGE_ME_openssl_rand_hex_32",
        'PEPPER = "unit-test-pepper-not-a-real-secret"',
        'TOKEN="' + "0" * 32 + '"',
        "sha256 = '" + HEX32 + "'",
        "/Users/<你的名字>/crypto-desk",
        "/home/runner/work/repo",
        "https://example.com/home/page",
        "ACME_EMAIL=ops@example.com",
        "socks5://127.0.0.1:1080",
        "2026-12-25T00:00:00.123456789:abc",
        "task-" + "a" * 30,
    ],
)
def test_ordinary_lines_are_not_reported(line: str) -> None:
    assert Rules().check_text("a", line) == ()


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.dev",
        "ops/.env",
        "ops/.env.market",
        "ops/prod.env",
        "relay.db",
        "x/market.db-wal",
        "b/relay.db.gz",
        "a.sqlite3",
        "certs/server.pem",
        "id_ed25519",
        "docs/01-调研.md",
        "docs/02-方案.md",
        "data/notes/x.json",
        "relay.log",
    ],
)
def test_files_that_never_belong_in_the_repo(path: str) -> None:
    assert Rules().check_path(path)


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "ops/.env.example",
        "ops/dev.env.example",
        "docs/03-P0-实现规格.md",
        "docs/010-x.md",
        "services/market/src/market/data/x.py",
        "web/src/lib/db.ts",
        "packages/common/src/common/dbaccess.py",
        "ops/tests/test_p4_env.sh",
    ],
)
def test_ordinary_files_pass(path: str) -> None:
    assert Rules().check_path(path) == ()


def test_local_words_match_text_and_paths_without_case() -> None:
    rules = Rules(load_words("# 注释\n\n  Codename  \nre:proj-\\d+\n"))
    assert [f.line for f in rules.check_text("a", "x\nCODENAME\nproj-12\nproj-x")] == [2, 3]
    assert rules.check_path("docs/codename.md")


def test_plain_words_are_not_treated_as_patterns() -> None:
    rules = Rules(load_words("a.b"))
    assert rules.check_text("f", "axb") == ()
    assert rules.check_text("f", "a.b")


@pytest.mark.parametrize("bad", ["ok\nre:(", "re:", "re:x*"])
def test_broken_word_list_is_rejected_without_echoing_it(bad: str) -> None:
    with pytest.raises(RuleError) as caught:
        load_words(bad)
    assert "(" not in str(caught.value)
    assert "行" in str(caught.value)


def test_local_secret_values_are_reported_by_name_only() -> None:
    rules = Rules(secrets={"RELAY_CODE_PEPPER": "s3cret-value"})
    found = rules.check_text("a.md", "前文 s3cret-value 后文")
    assert found == (Finding("本机 RELAY_CODE_PEPPER 的取值", "a.md", 1),)
    assert "s3cret-value" not in repr(found)


def test_env_secrets_keeps_only_real_secret_values() -> None:
    text = "\n".join(
        [
            "# RELAY_ADMIN_TOKEN=commented-out-value",
            "RELAY_CODE_PEPPER='pepper-value-1'",
            "export MARKET_HTTP_CONTACT=someone at example",
            "RELAY_INGEST_SECRET=CHANGE_ME_openssl_rand_hex_32",
            "NOTIFY_FEISHU_SECRET=",
            "RELAY_ADMIN_TOKEN=short",
            "MARKET_SYMBOL=BTC-long-enough",
            "MARKET_HTTP_PROXY=socks5://127.0.0.1:1080",
            "CHAIN_HTTP_PROXY=http://name:pass@proxy.example:1",
        ]
    )
    assert env_secrets([text, ""]) == {
        "RELAY_CODE_PEPPER": "pepper-value-1",
        "MARKET_HTTP_CONTACT": "someone at example",
        "CHAIN_HTTP_PROXY": "http://name:pass@proxy.example:1",
    }
