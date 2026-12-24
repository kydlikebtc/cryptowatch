"""推送前检查的整条链路：真实的 git 仓库、真实的 `git push`，远端是本地的裸仓库。"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
FAKE_TOKEN = "ghp_" + "a1B2" * 9
LOCAL_DOC = "docs/01-调研.md"
IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


class Repo:
    """临时仓库：带着这份脚本，装好钩子，远端是旁边的裸仓库。"""

    def __init__(self, root: Path) -> None:
        self.path = root / "work"
        self.remote = root / "remote.git"
        # git 从钩子里起进程时会带上 GIT_DIR 之类的变量，继承下去会指到外面的仓库。
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env = {**clean, **IDENTITY}
        self.path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("init", "-q", "--bare", str(self.remote))
        self.git("remote", "add", "origin", str(self.remote))
        shutil.copytree(
            SCRIPTS, self.path / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__")
        )
        self.commit("初始", {".gitignore": "__pycache__/\n.env\n"})

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args, cwd=self.path, env=self.env, capture_output=True, text=True, check=False
        )

    def git(self, *args: str) -> str:
        done = self.run("git", *args)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def commit(self, message: str, files: dict[str, str | None]) -> str:
        """写文件（None 表示删除）并提交，返回提交号。"""
        for name, text in files.items():
            target = self.path / name
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, "utf-8")
        self.git("add", "-Af")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def install(self) -> subprocess.CompletedProcess[str]:
        return self.run("bash", "scripts/install-hooks.sh")

    def push(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("git", "push", "-q", "origin", *(args or ("main",)))

    def scan(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("python3", "scripts/leak_scan.py", *args)

    def remote_has(self, ref: str) -> bool:
        return (
            self.run("git", "--git-dir", str(self.remote), "rev-parse", "-q", ref).returncode == 0
        )


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    made = Repo(tmp_path)
    assert made.install().returncode == 0
    return made


def test_clean_commits_are_pushed(repo: Repo) -> None:
    done = repo.push()
    assert done.returncode == 0, done.stderr
    assert repo.remote_has("main")


def test_fake_secret_blocks_the_push_and_is_not_printed(repo: Repo) -> None:
    sha = repo.commit("加配置", {"conf.py": f"\nT = '{FAKE_TOKEN}'\n"})
    done = repo.push()
    assert done.returncode != 0
    assert not repo.remote_has("main")
    assert f"conf.py:2（提交 {sha[:12]}）" in done.stderr
    assert FAKE_TOKEN not in done.stdout + done.stderr


@pytest.mark.parametrize("name", [LOCAL_DOC, "docs/02-方案.md", ".env", "x.db"])
def test_local_only_files_block_the_push(repo: Repo, name: str) -> None:
    repo.commit("误加", {name: "内容"})
    done = repo.push()
    assert done.returncode != 0
    assert name in done.stderr
    assert not repo.remote_has("main")


def test_removing_a_leak_in_a_later_commit_does_not_help(repo: Repo) -> None:
    repo.commit("误加", {LOCAL_DOC: "内容"})
    repo.commit("删掉", {LOCAL_DOC: None})
    assert repo.scan("tree").returncode == 0
    assert repo.push().returncode != 0
    assert repo.scan("history").returncode == 1


def test_only_new_commits_are_checked(repo: Repo) -> None:
    repo.commit("以前就在远端", {"old.py": FAKE_TOKEN})
    assert repo.push("--no-verify", "main").returncode == 0
    repo.commit("新的", {"new.py": "x = 1\n"})
    done = repo.push()
    assert done.returncode == 0, done.stderr
    assert "检查 1 个提交" in done.stderr


def test_new_branch_forced_push_deletion_and_tags(repo: Repo) -> None:
    repo.push()
    repo.git("checkout", "-q", "-b", "topic")
    repo.commit("一", {"a.py": "1\n"})
    assert repo.push("topic").returncode == 0
    repo.git("commit", "-q", "--amend", "-m", "改写")
    assert repo.push("--force", "topic").returncode == 0
    assert repo.push("--delete", "topic").returncode == 0
    repo.commit("二", {LOCAL_DOC: "x"})
    repo.git("tag", "-a", "v1", "-m", "标签")
    assert repo.push("v1").returncode != 0
    assert not repo.remote_has("v1")


def test_commit_message_and_merge_edits_are_checked(repo: Repo) -> None:
    repo.push()
    base = repo.commit("主线", {"a.py": "1\n"})
    repo.git("checkout", "-q", "-b", "side", "HEAD~1")
    repo.commit("分支", {"b.py": "2\n"})
    repo.git("merge", "-q", "--no-commit", base)
    repo.commit("合并时顺手加的", {"c.py": FAKE_TOKEN})
    done = repo.push("side")
    assert done.returncode != 0
    assert "c.py" in done.stderr
    repo.git("checkout", "-q", "main")
    repo.commit(f"说明里带了 {FAKE_TOKEN}", {})
    done = repo.push()
    assert done.returncode != 0
    assert "提交说明" in done.stderr


def test_local_words_and_local_secrets(repo: Repo) -> None:
    (repo.path / ".git/info/leak-words").write_text("内部代号\n", "utf-8")
    (repo.path / ".env").write_text("RELAY_CODE_PEPPER=only-on-this-machine\n", "utf-8")
    assert repo.scan("tree").returncode == 0
    (repo.path / "note.txt").write_text("内部代号\nonly-on-this-machine\n", "utf-8")
    done = repo.scan("tree")
    assert done.returncode == 1
    assert "note.txt:1" in done.stderr
    assert "本机 RELAY_CODE_PEPPER 的取值  note.txt:2" in done.stderr
    assert "内部代号" not in done.stderr
    assert "only-on-this-machine" not in done.stderr


def test_ignored_and_deleted_files_are_not_scanned(repo: Repo) -> None:
    (repo.path / ".env").write_text("x", "utf-8")
    (repo.path / ".gitignore").unlink()
    (repo.path / ".gitignore").write_text(".env\n__pycache__/\n", "utf-8")
    (repo.path / "scripts/shard.py").unlink(missing_ok=True)
    assert repo.scan("tree").returncode == 0


def test_a_check_that_cannot_run_blocks_the_push(repo: Repo) -> None:
    (repo.path / ".git/info/leak-words").write_text("re:(\n", "utf-8")
    done = repo.push()
    assert done.returncode != 0
    assert "没有做成" in done.stderr
    assert repo.scan("nonsense").returncode == 2
    assert repo.scan("history", "没有这个提交").returncode == 2


def test_old_checkout_without_the_hook_is_not_pushed_silently(repo: Repo) -> None:
    repo.commit("回到没有脚本的版本", {"scripts/hooks/pre-push": None})
    done = repo.push()
    assert done.returncode != 0
    assert "没有检查" in done.stderr


def test_installer_is_repeatable_and_never_overwrites_other_hooks(repo: Repo) -> None:
    assert repo.install().returncode == 0
    hook = repo.path / ".git/hooks/pre-push"
    hook.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    done = repo.install()
    assert done.returncode != 0
    assert "没有覆盖" in done.stderr
    assert hook.read_text("utf-8") == "#!/bin/sh\nexit 0\n"


def test_worktrees_share_the_installed_hook(repo: Repo) -> None:
    repo.git("worktree", "add", "-q", str(repo.path.parent / "second"), "-b", "second")
    repo.path = repo.path.parent / "second"
    repo.commit("误加", {LOCAL_DOC: "x"})
    assert repo.push("second").returncode != 0
