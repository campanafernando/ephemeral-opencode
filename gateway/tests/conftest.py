"""Shared fixtures: a fake workspace with real (small) git repositories.

No network, no production paths and no real credentials.  Tests may add local
fixtures in their own modules; this file is the stable shared base.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

_FAKE_PEM = "-----BEGIN " + "PRIVATE KEY-----\nFAKE\n-----END " + "PRIVATE KEY-----\n"

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Gateway Tests",
    "GIT_AUTHOR_EMAIL": "gateway-tests@example.invalid",
    "GIT_COMMITTER_NAME": "Gateway Tests",
    "GIT_COMMITTER_EMAIL": "gateway-tests@example.invalid",
    "GIT_TERMINAL_PROMPT": "0",
}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_GIT_ENV}
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )


def make_repo(path: Path, *, files: dict[str, str] | None = None, commits: int = 1) -> Path:
    """Create a git repo with deterministic commits.  Test helper only."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "Gateway Tests")
    _git(path, "config", "user.email", "gateway-tests@example.invalid")
    initial = files or {"README.md": "# fixture\n"}
    for name, content in initial.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "initial commit")
    for index in range(2, commits + 1):
        target = path / "README.md"
        target.write_text(f"# fixture\n\ncommit {index}\n", encoding="utf-8")
        _git(path, "add", "README.md")
        _git(path, "commit", "-q", "-m", f"commit {index}")
    return path


@dataclass(frozen=True)
class FakeWorkspace:
    root: Path
    projects_file: Path
    repos: dict[str, Path]


@pytest.fixture()
def fake_workspace(tmp_path: Path) -> FakeWorkspace:
    root = tmp_path / "workspace"
    root.mkdir()
    repos: dict[str, Path] = {}

    alpha = make_repo(
        root / "personal" / "alpha",
        files={
            "README.md": "# Alpha\n\nFixture repo.\n",
            "src/app.py": "print('alpha')\n",
            "docs/guide.md": "# Guide\n\nSafe documentation.\n",
        },
        commits=2,
    )
    # Dirty state: tracked modification + untracked file + sensitive files.
    (alpha / "src" / "app.py").write_text("print('alpha changed')\n", encoding="utf-8")
    (alpha / "notes.md").write_text("untracked note\n", encoding="utf-8")
    (alpha / ".env").write_text("API_TOKEN=should-never-leak\n", encoding="utf-8")
    (alpha / "node_modules" / "pkg").mkdir(parents=True)
    (alpha / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (alpha / "private.pem").write_text(_FAKE_PEM, encoding="utf-8")
    repos["personal/alpha"] = alpha

    beta = make_repo(
        root / "z2" / "beta",
        files={"README.md": "# Beta\n", "package.json": '{"name":"beta"}\n'},
    )
    repos["z2/beta"] = beta

    gamma = make_repo(
        root / "infra" / "gamma",
        files={"README.md": "# Gamma\n", "Dockerfile": "FROM scratch\n"},
    )
    repos["infra/gamma"] = gamma

    discovered = make_repo(
        root / "personal" / "discovered",
        files={"README.md": "# Discovered outside PROJECTS.md\n"},
    )
    repos["personal/discovered"] = discovered

    restricted = make_repo(
        root / "z2" / "distributed-config",
        files={"README.md": "# Restricted\n", "secrets.env": "TOKEN=never\n"},
    )
    (restricted / "private.pem").write_text(_FAKE_PEM, encoding="utf-8")
    repos["z2/distributed-config"] = restricted

    not_a_repo = root / "personal" / "not-a-repo"
    not_a_repo.mkdir()
    (not_a_repo / "README.md").write_text("# not git\n", encoding="utf-8")

    projects_file = root / "PROJECTS.md"
    projects_file.write_text(
        "# fake workspace\n\n"
        "## personal\n"
        "- `personal/alpha` — https://user:operator@example.com/example/alpha.git\n"
        "\n"
        "## z2\n"
        "- `z2/beta` — https://github.com/example/beta.git\n"
        "- `z2/distributed-config` — https://github.com/example/private.git\n"
        "\n"
        "## infra\n"
        "- `infra/gamma` — file:///srv/git/gamma.git\n",
        encoding="utf-8",
    )
    return FakeWorkspace(root=root, projects_file=projects_file, repos=repos)
