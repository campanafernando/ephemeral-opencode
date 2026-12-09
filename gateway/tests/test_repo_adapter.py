from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gateway.adapters import repo as repo_module
from gateway.adapters.repo import RepoAdapter
from gateway.config import GatewayConfig
from gateway.errors import (
    FileNotAllowed,
    FileTooLarge,
    GitError,
    GitTimeout,
    PathNotAllowed,
    ProjectAccessDenied,
    ProjectNotFound,
)
from gateway.models import Project
from gateway.registry import ProjectRegistry
from gateway.tests.conftest import make_repo

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Gateway Tests",
    "GIT_AUTHOR_EMAIL": "gateway-tests@example.invalid",
    "GIT_COMMITTER_NAME": "Gateway Tests",
    "GIT_COMMITTER_EMAIL": "gateway-tests@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
    "TZ": "UTC",
}

_FAKE_PEM = (
    "-----BEGIN " + "PRIVATE KEY-----\nFAKE\n-----END " + "PRIVATE KEY-----\n"
)


def adapter_for(fake_workspace, **overrides) -> tuple[RepoAdapter, GatewayConfig, ProjectRegistry]:
    config = replace(
        GatewayConfig(
            workspace_root=fake_workspace.root,
            projects_file=fake_workspace.projects_file,
        ),
        **overrides,
    )
    registry = ProjectRegistry(config)
    return RepoAdapter(config, registry), config, registry


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=check,
    )


def git_raw(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=check,
    )


def completed(args, stdout: str = "", stderr: str = "", code: int = 0):
    return subprocess.CompletedProcess(args=args, returncode=code, stdout=stdout, stderr=stderr)


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
        pytest.skip("symlinks are not available")


# ---------------------------------------------------------------------------
# status / branch / commit / upstream
# ---------------------------------------------------------------------------


def test_clean_repo_status(fake_workspace) -> None:
    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("z2/beta")

    assert status.project_id == "z2/beta"
    assert status.branch == "main"
    assert status.head is not None and len(status.head) >= 7
    assert status.last_commit is not None
    assert status.last_commit.hash == status.head
    assert status.last_commit.short_hash
    assert status.last_commit.hash.startswith(status.last_commit.short_hash)
    assert status.last_commit.subject == "initial commit"
    assert status.last_commit.author == "Gateway Tests"
    assert status.last_commit.committed_at
    assert status.clean is True
    assert (status.staged, status.modified, status.untracked, status.conflicted) == (0, 0, 0, 0)
    assert status.upstream is None
    assert status.ahead == 0 and status.behind == 0
    assert status.diff_summary == ""
    assert status.captured_at.endswith("Z")


def test_dirty_repo_status_and_diff_summary(fake_workspace) -> None:
    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("personal/alpha")

    assert status.branch == "main"
    assert status.staged == 0
    assert status.modified == 1
    assert status.untracked >= 1
    assert status.conflicted == 0
    assert status.clean is False
    assert "src/app.py" in status.diff_summary
    assert "1 file changed" in status.diff_summary
    assert status.diff_summary.startswith("unstaged:")
    assert "should-never-leak" not in status.diff_summary


def test_rename_delete_untracked_counts(fake_workspace) -> None:
    repo = fake_workspace.repos["z2/beta"]
    git(repo, "mv", "README.md", "RENAMED.md")
    (repo / "package.json").unlink()
    (repo / "new.md").write_text("new\n", encoding="utf-8")

    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("z2/beta")

    assert status.staged == 1
    assert status.modified == 1
    assert status.untracked == 1
    assert status.conflicted == 0
    assert status.clean is False
    assert "RENAMED.md" in status.diff_summary
    assert "package.json" in status.diff_summary


def test_merge_conflict_is_reported(fake_workspace) -> None:
    repo = fake_workspace.repos["z2/beta"]
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "README.md").write_text("# side\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "side change")
    git(repo, "checkout", "-q", "main")
    (repo / "README.md").write_text("# main\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "main change")
    merge = git(repo, "merge", "side", check=False)
    assert merge.returncode != 0

    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("z2/beta")
    assert status.branch == "main"
    assert status.conflicted == 1
    assert status.clean is False


def test_unborn_head_and_detached_head(fake_workspace) -> None:
    unborn = fake_workspace.root / "personal" / "unborn"
    unborn.mkdir(parents=True)
    git_raw("init", "-q", "-b", "main", str(unborn))

    adapter, _, registry = adapter_for(fake_workspace)
    status = adapter.status("personal/unborn")
    assert status.branch == "main"
    assert status.head is None
    assert status.last_commit is None
    assert status.clean is True
    assert status.diff_summary == ""

    (unborn / "notes.md").write_text("untracked\n", encoding="utf-8")
    status = adapter.status("personal/unborn")
    assert status.untracked == 1
    assert status.clean is False
    assert status.last_commit is None

    beta = fake_workspace.repos["z2/beta"]
    git(beta, "checkout", "-q", "--detach", "HEAD")
    status = adapter.status("z2/beta")
    assert status.branch is None
    assert status.head is not None
    assert status.last_commit is not None
    assert status.last_commit.hash == status.head
    assert status.clean is True
    assert status.upstream is None

    assert registry.get("personal/unborn").discovered is True


def test_upstream_ahead_behind_with_local_bare_repo(fake_workspace, tmp_path) -> None:
    seed = make_repo(tmp_path / "seed", commits=1)
    bare = tmp_path / "origin.git"
    git_raw("clone", "-q", "--bare", str(seed), str(bare))
    repo = fake_workspace.root / "personal" / "cloned"
    git_raw("clone", "-q", str(bare), str(repo))
    git(repo, "config", "user.name", "Gateway Tests")
    git(repo, "config", "user.email", "gateway-tests@example.invalid")

    (repo / "README.md").write_text("# local ahead\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "local ahead")

    other = tmp_path / "other"
    git_raw("clone", "-q", str(bare), str(other))
    git(other, "config", "user.name", "Gateway Tests")
    git(other, "config", "user.email", "gateway-tests@example.invalid")
    (other / "OTHER.md").write_text("remote behind\n", encoding="utf-8")
    git(other, "add", "OTHER.md")
    git(other, "commit", "-q", "-m", "remote change")
    git(other, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")

    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("personal/cloned")
    assert status.branch == "main"
    assert status.upstream == "origin/main"
    assert status.ahead == 1
    assert status.behind == 1
    assert status.clean is True


def test_status_parses_porcelain_v2_counters_and_ab(fake_workspace) -> None:
    adapter, _, _ = adapter_for(fake_workspace)
    head = "a" * 40
    status_text = (
        f"# branch.oid {head}\n"
        "# branch.head main\n"
        "# branch.upstream origin/main\n"
        "# branch.ab +2 -3\n"
        "1 M. N... 100644 100644 100644 aaa aaa one.txt\n"
        "1 .M N... 100644 100644 100644 aaa aaa two.txt\n"
        "1 MM N... 100644 100644 100644 aaa aaa three.txt\n"
        "2 R. N... 100644 100644 100644 aaa aaa new.txt\told.txt\n"
        "u UU N... 100644 100644 100644 aaa aaa conflict.txt\n"
        "? untracked.txt\n"
    )
    log_text = (
        f"{head}\x00{head[:7]}\x00subject\x00author"
        "\x002026-01-01T00:00:00+00:00\n"
    )

    def runner(args, cwd, timeout):
        if "status" in args:
            return completed(args, status_text)
        if "log" in args:
            return completed(args, log_text)
        return completed(args, "")

    adapter = RepoAdapter(adapter.config, adapter.registry, git_runner=runner)
    status = adapter.status("personal/alpha")
    assert status.branch == "main"
    assert status.head == head
    assert status.upstream == "origin/main"
    assert status.ahead == 2
    assert status.behind == 3
    assert status.staged == 3
    assert status.modified == 2
    assert status.untracked == 1
    assert status.conflicted == 1
    assert status.clean is False


def test_worktree_git_file_status(fake_workspace) -> None:
    main_repo = make_repo(fake_workspace.root / "personal" / "main-worktree")
    worktree = fake_workspace.root / "personal" / "linked-worktree"
    git_raw(
        "-C",
        str(main_repo),
        "worktree",
        "add",
        "-q",
        "-b",
        "linked",
        str(worktree),
    )
    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("personal/linked-worktree")
    assert status.branch == "linked"
    assert status.clean is True
    assert status.last_commit is not None


# ---------------------------------------------------------------------------
# diff summary
# ---------------------------------------------------------------------------


def test_diff_summary_is_bounded_and_redacted(fake_workspace) -> None:
    repo = fake_workspace.repos["z2/beta"]
    email_name = "user@example.com.md"
    (repo / email_name).write_text("initial\n", encoding="utf-8")
    for index in range(8):
        (repo / f"file-{index}.md").write_text("initial\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "files for diff")

    (repo / email_name).write_text("changed\n", encoding="utf-8")
    for index in range(8):
        (repo / f"file-{index}.md").write_text("changed\n", encoding="utf-8")

    adapter, _, _ = adapter_for(fake_workspace, max_diff_lines=5)
    summary = adapter.diff_summary("z2/beta")
    assert len(summary.splitlines()) <= 5
    assert "(truncated)" in summary
    assert "user@example.com" not in summary

    adapter, _, _ = adapter_for(fake_workspace)
    full = adapter.diff_summary("z2/beta")
    assert "<EMAIL>" in full
    assert "user@example.com" not in full
    assert "1 file changed" not in full  # more than one file, just a smoke check


def test_diff_summary_binary_does_not_leak_bytes(fake_workspace) -> None:
    repo = fake_workspace.repos["z2/beta"]
    (repo / "logo.bin").write_bytes(b"\x00\x01\x02")
    git(repo, "add", "logo.bin")
    git(repo, "commit", "-q", "-m", "add binary")
    (repo / "logo.bin").write_bytes(b"\x00\x03\x04\x05")

    adapter, _, _ = adapter_for(fake_workspace)
    summary = adapter.diff_summary("z2/beta")
    assert "logo.bin" in summary
    assert "\x00" not in summary


def test_commit_subject_and_author_are_redacted_and_bounded(fake_workspace) -> None:
    repo = fake_workspace.repos["z2/beta"]
    subject = "ação 🚀 api_key=supersecret " + ("x" * 400) + " user@example.com"
    git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        subject,
        "--author",
        "user@example.com <gateway-tests@example.invalid>",
    )
    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("z2/beta")
    assert status.last_commit is not None
    assert "ação" in status.last_commit.subject
    assert "supersecret" not in status.last_commit.subject
    assert "user@example.com" not in status.last_commit.subject
    assert len(status.last_commit.subject) <= 300
    assert status.last_commit.author == "<EMAIL>"


# ---------------------------------------------------------------------------
# errors / runner contract
# ---------------------------------------------------------------------------


def test_git_timeout_and_error_are_controlled(fake_workspace) -> None:
    _, config, registry = adapter_for(fake_workspace)

    def timeout_runner(args, cwd, timeout):
        raise subprocess.TimeoutExpired(args, timeout)

    adapter = RepoAdapter(config, registry, git_runner=timeout_runner)
    with pytest.raises(GitTimeout):
        adapter.status("personal/alpha")

    def timeout_error_runner(args, cwd, timeout):
        raise TimeoutError("timed out")

    adapter = RepoAdapter(config, registry, git_runner=timeout_error_runner)
    with pytest.raises(GitTimeout):
        adapter.status("personal/alpha")

    def missing_git(args, cwd, timeout):
        raise FileNotFoundError("git")

    adapter = RepoAdapter(config, registry, git_runner=missing_git)
    with pytest.raises(GitError):
        adapter.status("personal/alpha")

    def failing(args, cwd, timeout):
        return completed(
            args,
            stderr=(
                "fatal: detected dubious ownership in repository at "
                f"{fake_workspace.repos['personal/alpha']} "
                "and /etc/passwd token=supersecret"
            ),
            code=128,
        )

    adapter = RepoAdapter(config, registry, git_runner=failing)
    with pytest.raises(GitError) as error:
        adapter.status("personal/alpha")
    message = str(error.value)
    assert "dubious ownership" in message
    assert "supersecret" not in message
    assert str(fake_workspace.repos["personal/alpha"]) not in message
    assert "/etc/passwd" not in message
    assert "<workspace>" in message

    def invalid_result(args, cwd, timeout):
        return None

    adapter = RepoAdapter(config, registry, git_runner=invalid_result)
    with pytest.raises(GitError):
        adapter.status("personal/alpha")


def test_status_tolerates_log_and_diff_failures(fake_workspace) -> None:
    _, config, registry = adapter_for(fake_workspace)

    def runner(args, cwd, timeout):
        if "status" in args:
            return completed(args, "# branch.oid (initial)\n# branch.head main\n")
        return completed(args, stderr="fatal: no commits yet", code=128)

    adapter = RepoAdapter(config, registry, git_runner=runner)
    status = adapter.status("personal/alpha")
    assert status.branch == "main"
    assert status.head is None
    assert status.last_commit is None
    assert status.diff_summary == ""
    assert status.clean is True


def test_argv_is_fixed_shell_false_and_env_is_hardened(fake_workspace, monkeypatch) -> None:
    _, config, registry = adapter_for(fake_workspace)
    expected_path = registry.resolve_path("personal/alpha")
    calls: list[tuple[list[str], dict]] = []
    head = "b" * 40

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if "status" in args:
            stdout = f"# branch.oid {head}\n# branch.head main\n"
        elif "log" in args:
            stdout = (
                f"{head}\x00{head[:7]}\x00subject\x00author"
                "\x002026-01-01T00:00:00+00:00\n"
            )
        else:
            stdout = " file.md | 1 +\n 1 file changed, 1 insertion(+)\n"
        return completed(args, stdout)

    monkeypatch.setattr(repo_module.subprocess, "run", fake_run)
    adapter = RepoAdapter(config, registry)
    status = adapter.status("personal/alpha")
    assert status.branch == "main"

    assert calls
    forbidden = {"fetch", "pull", "push", "remote", "checkout", "add", "commit", "reset", "clone"}
    for argv, kwargs in calls:
        assert isinstance(argv, list)
        assert argv[0] == "git"
        assert argv[1] == "-C"
        assert argv[2] == str(expected_path)
        assert "--no-pager" in argv
        safe_index = argv.index("-c")
        assert argv[safe_index + 1] == f"safe.directory={expected_path}"
        assert kwargs["shell"] is False
        assert kwargs["timeout"] == config.git_timeout_seconds
        assert kwargs["cwd"] == str(expected_path)
        env = kwargs["env"]
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_OPTIONAL_LOCKS"] == "0"
        assert env["GIT_PAGER"] == "cat"
        assert env["LC_ALL"] == "C"
        assert not (set(argv) & forbidden)

    status_argv = next(argv for argv, _ in calls if "status" in argv)
    log_argv = next(argv for argv, _ in calls if "log" in argv)
    diff_argv = [argv for argv, _ in calls if "diff" in argv]
    assert "--porcelain=v2" in status_argv
    assert status_argv[-1] == "--"
    assert "--no-color" in log_argv
    assert len(diff_argv) == 2
    assert any("--cached" in argv for argv in diff_argv)
    for argv in diff_argv:
        assert "--stat" in argv
        assert "--no-ext-diff" in argv
        assert "--no-textconv" in argv
        assert "--no-color" in argv
        assert argv[-1] == "--"


def test_safe_directory_works_for_other_uid_repo(fake_workspace) -> None:
    if os.geteuid() != 0 or not hasattr(os, "chown"):  # pragma: no cover
        pytest.skip("chown test requires root")

    foreign = make_repo(fake_workspace.root / "personal" / "foreign")
    try:
        for path in [foreign, *foreign.rglob("*")]:
            os.chown(path, 65534, 65534, follow_symlinks=False)
    except (OSError, PermissionError):  # pragma: no cover
        pytest.skip("chown is not available")

    raw = git(foreign, "status", "--porcelain=v2", "--branch", check=False)
    if raw.returncode == 0:  # pragma: no cover - host has a global safe.directory
        pytest.skip("git does not enforce dubious ownership on this host")
    assert "dubious ownership" in raw.stderr

    adapter, _, _ = adapter_for(fake_workspace)
    status = adapter.status("personal/foreign")
    assert status.branch == "main"
    assert status.clean is True
    assert status.last_commit is not None


# ---------------------------------------------------------------------------
# file listing / reading
# ---------------------------------------------------------------------------


def test_list_files_allowlist_and_denylist(fake_workspace) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    (alpha / ".venv" / "lib").mkdir(parents=True)
    (alpha / ".venv" / "lib" / "x.py").write_text("secret\n", encoding="utf-8")
    (alpha / "__pycache__").mkdir()
    (alpha / "__pycache__" / "x.pyc").write_bytes(b"\x00\x01")
    (alpha / "credentials.json").write_text('{"token": "fake"}\n', encoding="utf-8")
    (alpha / "UPPER.MD").write_text("# upper\n", encoding="utf-8")

    adapter, _, _ = adapter_for(fake_workspace)
    listed = adapter.list_files("personal/alpha")
    assert [entry.path for entry in listed] == sorted(entry.path for entry in listed)
    entries = {entry.path: entry for entry in listed}
    assert "README.md" in entries
    assert "docs" in entries
    assert "docs/guide.md" in entries
    assert "src" in entries
    assert "src/app.py" in entries
    assert entries["README.md"].kind == "file"
    assert entries["README.md"].readable is True
    assert entries["README.md"].size is not None
    assert entries["docs"].kind == "dir"
    assert entries["docs"].readable is False
    assert entries["UPPER.MD"].readable is True

    for denied in (
        ".env",
        "private.pem",
        "credentials.json",
        ".venv",
        ".venv/lib/x.py",
        "__pycache__",
        "node_modules",
        "node_modules/pkg/index.js",
        ".git",
        ".git/config",
    ):
        assert denied not in entries

    src_entries = adapter.list_files("personal/alpha", "src")
    assert [entry.path for entry in src_entries] == ["src/app.py"]
    assert adapter.list_files("personal/alpha", ".") == adapter.list_files("personal/alpha")

    gamma_entries = {entry.path: entry for entry in adapter.list_files("infra/gamma")}
    assert gamma_entries["Dockerfile"].readable is True
    assert adapter.read_file("personal/alpha", "UPPER.MD").content == "# upper\n"

    truncated, _, _ = adapter_for(fake_workspace, max_list_entries=2)
    assert len(truncated.list_files("personal/alpha")) == 2


def test_list_files_traversal_and_symlink_escape(fake_workspace, tmp_path) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("outside\n", encoding="utf-8")
    _symlink(outside, alpha / "escape-dir")
    _symlink(outside / "secret.md", alpha / "escape.md")
    _symlink(alpha / ".env", alpha / "innocent.md")
    _symlink(alpha / "README.md", alpha / "alias.md")
    _symlink(alpha / "loop", alpha / "loop")

    adapter, _, _ = adapter_for(fake_workspace)
    entries = {entry.path: entry for entry in adapter.list_files("personal/alpha")}
    assert "escape-dir" not in entries
    assert "escape.md" not in entries
    assert "innocent.md" not in entries
    assert "loop" not in entries
    assert entries["alias.md"].readable is True

    for bad in ("..", "../z2", "/etc", "..\\z2", "node_modules", "docs//x", "~"):
        with pytest.raises(PathNotAllowed):
            adapter.list_files("personal/alpha", bad)


def test_read_file_allowed_content(fake_workspace) -> None:
    adapter, _, _ = adapter_for(fake_workspace)
    content = adapter.read_file("personal/alpha", "README.md")
    assert content.path == "README.md"
    assert content.content == "# fixture\n\ncommit 2\n"
    assert content.bytes_read == len(content.content.encode("utf-8"))
    assert content.truncated is False
    assert content.redacted is False

    assert "Safe documentation" in adapter.read_file("personal/alpha", "docs/guide.md").content
    assert "alpha" in adapter.read_file("personal/alpha", "src/app.py").content
    assert "FROM scratch" in adapter.read_file("infra/gamma", "Dockerfile").content


def test_read_file_denies_names_dirs_and_extensions(fake_workspace) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    (alpha / ".venv" / "lib").mkdir(parents=True)
    (alpha / ".venv" / "lib" / "x.py").write_text("secret\n", encoding="utf-8")
    (alpha / "credentials.json").write_text('{"token": "fake"}\n', encoding="utf-8")
    (alpha / "secrets.yml").write_text("token: fake\n", encoding="utf-8")
    (alpha / "service.json").write_text('{"token": "fake"}\n', encoding="utf-8")
    (alpha / "image.png").write_bytes(b"\x89PNG\r\n")
    (alpha / ".env.local").write_text("TOKEN=fake\n", encoding="utf-8")

    adapter, _, _ = adapter_for(fake_workspace)
    for denied in (
        ".env",
        ".env.local",
        "private.pem",
        "credentials.json",
        "secrets.yml",
        "service.json",
        "node_modules/pkg/index.js",
        ".venv/lib/x.py",
        ".git/config",
        "image.png",
        "missing.md",
        "src",
    ):
        with pytest.raises(FileNotAllowed):
            adapter.read_file("personal/alpha", denied)


def test_read_file_traversal_and_symlink_escape(fake_workspace, tmp_path) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("outside\n", encoding="utf-8")
    _symlink(outside / "secret.md", alpha / "escape.md")
    _symlink(alpha / ".env", alpha / "alias-secret.md")
    _symlink(alpha / "README.md", alpha / "alias-ok.md")
    _symlink(alpha / "loop.md", alpha / "loop.md")

    adapter, _, _ = adapter_for(fake_workspace)
    assert "fixture" in adapter.read_file("personal/alpha", "alias-ok.md").content

    for bad in (
        "../outside.md",
        "/etc/passwd",
        "docs/../../outside.md",
        "..\\outside.md",
        "docs//guide.md",
        "./README.md",
        "README.md/",
        "~",
        "~/.ssh/id_rsa",
        "README.md\x00",
        "%2e%2e/README.md",
    ):
        with pytest.raises(PathNotAllowed):
            adapter.read_file("personal/alpha", bad)

    with pytest.raises(FileNotAllowed):
        adapter.read_file("personal/alpha", "missing.md")
    with pytest.raises(PathNotAllowed):
        adapter.read_file("personal/alpha", "escape.md")
    with pytest.raises(FileNotAllowed):
        adapter.read_file("personal/alpha", "alias-secret.md")
    with pytest.raises(PathNotAllowed):
        adapter.read_file("personal/alpha", "loop.md")


def test_read_file_truncation_binary_and_invalid_utf8(fake_workspace) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    (alpha / "exact.md").write_text("a" * 1024, encoding="utf-8")
    (alpha / "over.md").write_text("a" * 1025, encoding="utf-8")
    (alpha / "big.md").write_text("a" * 5000, encoding="utf-8")
    (alpha / "invalid.md").write_bytes(b"hello \xff world")
    (alpha / "binary.md").write_bytes(b"abc\x00def")

    adapter, _, _ = adapter_for(fake_workspace, max_read_bytes=1024)
    exact = adapter.read_file("personal/alpha", "exact.md")
    assert exact.truncated is False
    assert exact.bytes_read == 1024
    assert len(exact.content) == 1024

    over = adapter.read_file("personal/alpha", "over.md")
    assert over.truncated is True
    assert over.bytes_read == 1024
    assert len(over.content) == 1024

    big = adapter.read_file("personal/alpha", "big.md")
    assert big.truncated is True
    assert big.bytes_read == 1024

    invalid = adapter.read_file("personal/alpha", "invalid.md")
    assert invalid.truncated is False
    assert "hello" in invalid.content
    assert "\ufffd" in invalid.content
    assert invalid.redacted is False

    with pytest.raises(FileNotAllowed):
        adapter.read_file("personal/alpha", "binary.md")


def test_read_file_too_large(fake_workspace) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    huge = alpha / "huge.md"
    with huge.open("wb") as handle:
        handle.truncate(5 * 1024 * 1024)

    adapter, _, _ = adapter_for(fake_workspace, max_read_bytes=1024)
    with pytest.raises(FileTooLarge):
        adapter.read_file("personal/alpha", "huge.md")


def test_read_file_redaction(fake_workspace) -> None:
    alpha = fake_workspace.repos["personal/alpha"]
    (alpha / "contact.md").write_text(
        "Authorization: Bearer abcdefghijklmnop\n"
        "api_key=super-secret\n"
        "contact user@example.com phone +55 11 99999-0000\n"
        + _FAKE_PEM,
        encoding="utf-8",
    )
    adapter, _, _ = adapter_for(fake_workspace)
    content = adapter.read_file("personal/alpha", "contact.md")
    assert content.redacted is True
    assert "abcdefghijklmnop" not in content.content
    assert "super-secret" not in content.content
    assert "user@example.com" not in content.content
    assert "+55 11 99999-0000" not in content.content
    assert "BEGIN " + "PRIVATE KEY" not in content.content
    assert "<EMAIL>" in content.content
    assert content.bytes_read > 0


def test_file_methods_do_not_run_git(fake_workspace) -> None:
    _, config, registry = adapter_for(fake_workspace)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("file operations must not run git")

    adapter = RepoAdapter(config, registry, git_runner=forbidden)
    assert adapter.list_files("personal/alpha")
    assert adapter.read_file("personal/alpha", "README.md").content


# ---------------------------------------------------------------------------
# project resolution / clocks
# ---------------------------------------------------------------------------


def test_project_object_and_errors(fake_workspace) -> None:
    adapter, _, registry = adapter_for(fake_workspace)
    project = registry.get("personal/alpha")
    assert adapter.status(project).project_id == "personal/alpha"

    with pytest.raises(ProjectNotFound):
        adapter.status("personal/missing")
    with pytest.raises(ProjectAccessDenied):
        adapter.status("z2/distributed-config")
    with pytest.raises(ProjectAccessDenied):
        adapter.read_file("z2/distributed-config", "README.md")

    outside = make_repo(fake_workspace.root.parent / "outside-repo")
    external = Project(
        id="outside/repo",
        group="outside",
        name="repo",
        path=str(outside),
    )
    with pytest.raises(PathNotAllowed):
        adapter.status(external)


def test_path_keyword_compatibility(fake_workspace) -> None:
    adapter, _, registry = adapter_for(fake_workspace)
    assert registry.get_project("personal/alpha").id == "personal/alpha"
    listed = adapter.list_files("personal/alpha", path="src")
    assert [entry.path for entry in listed] == ["src/app.py"]
    assert "fixture" in adapter.read_file("personal/alpha", path="README.md").content


def test_clock_is_injectable(fake_workspace) -> None:
    _, config, registry = adapter_for(fake_workspace)
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    adapter = RepoAdapter(config, registry, clock=lambda: fixed)
    assert adapter.status("z2/beta").captured_at == "2026-01-02T03:04:05Z"


def test_non_git_and_corrupt_git_projects_fail_closed(fake_workspace) -> None:
    plain = fake_workspace.root / "personal" / "plain"
    plain.mkdir()
    (plain / "README.md").write_text("# plain\n", encoding="utf-8")
    corrupt = fake_workspace.root / "personal" / "corrupt"
    (corrupt / ".git").mkdir(parents=True)
    with fake_workspace.projects_file.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n## personal\n"
            "- `personal/plain` — https://example.invalid/plain.git\n"
            "- `personal/corrupt` — https://example.invalid/corrupt.git\n"
        )

    adapter, _, _ = adapter_for(fake_workspace)
    with pytest.raises(GitError):
        adapter.status("personal/plain")
    with pytest.raises(GitError):
        adapter.status("personal/corrupt")

    # File reads still work for a listed non-git project; only git operations
    # require a repository.
    assert adapter.read_file("personal/plain", "README.md").content == "# plain\n"
