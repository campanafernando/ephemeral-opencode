from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from gateway.config import DEFAULT_EXCLUDED_PROJECTS, GatewayConfig
from gateway.errors import ProjectAccessDenied, ProjectNotFound
from gateway.registry import ProjectRegistry, WORKSPACE_GROUPS, normalize_project_id
from gateway.tests.conftest import make_repo


def registry_for(fake_workspace, **overrides) -> ProjectRegistry:
    config = replace(
        GatewayConfig(
            workspace_root=fake_workspace.root,
            projects_file=fake_workspace.projects_file,
        ),
        **overrides,
    )
    return ProjectRegistry(config)


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
        pytest.skip("symlinks are not available")


def test_parses_index_discovers_repos_and_sanitizes_remotes(fake_workspace) -> None:
    registry = registry_for(fake_workspace)

    projects = registry.list_projects()
    assert [project.id for project in projects] == [
        "infra/gamma",
        "personal/alpha",
        "personal/discovered",
        "z2/beta",
    ]
    assert registry.groups() == ["infra", "personal", "z2"]

    alpha = registry.get("personal/alpha")
    beta = registry.get("z2/beta")
    gamma = registry.get("infra/gamma")
    discovered = registry.get("personal/discovered")

    assert alpha.remote == "https://github.com/example/alpha.git"
    assert beta.remote == "https://github.com/example/beta.git"
    assert gamma.remote == "file:///srv/git/gamma.git"
    assert discovered.remote is None
    assert discovered.discovered is True
    assert alpha.discovered is False
    assert beta.discovered is False
    assert gamma.discovered is False
    assert Path(alpha.path).is_absolute()
    assert alpha.relative_path == "personal/alpha"

    assert [project.id for project in registry.list_projects("personal")] == [
        "personal/alpha",
        "personal/discovered",
    ]
    assert [project.id for project in registry.list_projects("infra")] == ["infra/gamma"]
    assert registry.list_projects("missing") == []
    assert registry.require("personal/alpha") == alpha

    assert registry.resolve_path("personal/alpha") == fake_workspace.repos["personal/alpha"].resolve()

    assert "z2/distributed-config" not in {project.id for project in projects}
    with pytest.raises(ProjectAccessDenied):
        registry.get("z2/distributed-config")
    with pytest.raises(ProjectAccessDenied):
        registry.resolve_path("z2/distributed-config")
    with pytest.raises(ProjectNotFound):
        registry.get("personal/missing")


def test_markdown_variants_crlf_code_fences_and_invalid_lines(fake_workspace) -> None:
    content = """\
# fake index

## personal
```markdown
## personal
- `personal/discovered` — https://github.com/example/fenced.git
```

* `personal/alpha` - https://user:operator@example.com/example/alpha.git?token=synthetic#frag
-   `personal/discovered`   –   operator@example.com:example/discovered.git
- `personal/missing` — https://example.invalid/missing.git
- `../escape` — https://example.invalid/escape.git
- `/etc/passwd` — https://example.invalid/abs.git
- `personal//alpha` — https://example.invalid/double-slash.git
- `personal/alpha/` — https://example.invalid/trailing.git
- `personal\\alpha` — https://example.invalid/backslash.git
- `z2/beta` — https://example.invalid/wrong-group.git
- not-a-backtick-entry — https://example.invalid/nope.git
    - `personal/alpha` — https://example.invalid/indented-code.git

## z2
- `z2/beta` — ssh://operator@example.com/example/beta.git
"""
    fake_workspace.projects_file.write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
    registry = registry_for(fake_workspace)

    alpha = registry.get("personal/alpha")
    discovered = registry.get("personal/discovered")
    beta = registry.get("z2/beta")

    assert alpha.remote == "https://github.com/example/alpha.git"
    assert discovered.remote == "ssh://github.com/example/discovered.git"
    assert beta.remote == "ssh://github.com/example/beta.git"
    assert discovered.discovered is False
    assert "personal/missing" not in {project.id for project in registry.list_projects()}
    assert "escape" not in {project.id for project in registry.list_projects()}

    # The code fence and indented block must not override the real entries.
    assert "fenced" not in (alpha.remote or "")
    assert "indented-code" not in (alpha.remote or "")


def test_missing_empty_and_invalid_encoding_indexes_still_discover(fake_workspace) -> None:
    missing = fake_workspace.root / "does-not-exist.md"
    registry = ProjectRegistry(
        GatewayConfig(workspace_root=fake_workspace.root, projects_file=missing)
    )
    projects = registry.list_projects()
    assert [project.id for project in projects] == [
        "infra/gamma",
        "personal/alpha",
        "personal/discovered",
        "z2/beta",
    ]
    assert all(project.discovered for project in projects)
    assert all(project.remote is None for project in projects)
    assert registry.list_projects("infra")[0].id == "infra/gamma"

    fake_workspace.projects_file.write_bytes(
        b"\xff\xfe invalid prefix\n## personal\n"
        b"- `personal/alpha` \xe2\x80\x94 https://user:operator@example.com/example/alpha.git?x=1\n"
    )
    registry = registry_for(fake_workspace)
    assert registry.get("personal/alpha").remote == "https://github.com/example/alpha.git"
    assert registry.get("personal/alpha").discovered is False


def test_projects_file_outside_workspace_is_ignored(fake_workspace, monkeypatch) -> None:
    outside = fake_workspace.root.parent / "outside-projects.md"
    outside.write_text(
        "## personal\n- `personal/outside` — https://example.invalid/outside.git\n",
        encoding="utf-8",
    )
    registry = ProjectRegistry(
        GatewayConfig(workspace_root=fake_workspace.root, projects_file=outside)
    )
    assert registry.projects_file_ignored is True
    assert "personal/outside" not in {project.id for project in registry.list_projects()}
    # The safe workspace default is used instead.
    assert registry.get("personal/alpha").remote == "https://github.com/example/alpha.git"

    original_open = Path.open

    def guarded_open(self, *args, **kwargs):
        if self == Path("/etc/passwd"):
            raise AssertionError("registry must not read outside the workspace")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    registry = ProjectRegistry(
        GatewayConfig(workspace_root=fake_workspace.root, projects_file=Path("/etc/passwd"))
    )
    assert registry.projects_file_ignored is True
    assert registry.get("personal/alpha").id == "personal/alpha"


def test_project_id_normalization_is_strict() -> None:
    assert normalize_project_id("personal/alpha") == "personal/alpha"
    assert normalize_project_id(" personal/alpha ") == "personal/alpha"
    assert normalize_project_id(Path("personal/alpha")) == "personal/alpha"
    assert normalize_project_id("personal/ação") == "personal/ação"
    assert normalize_project_id("personal/repo com espaço") == "personal/repo com espaço"

    for invalid in (
        None,
        "",
        " ",
        "/etc/passwd",
        "../escape",
        "personal/../../z2/beta",
        "personal/alpha/..",
        "personal//alpha",
        "personal/alpha/",
        "./personal/alpha",
        "personal\\alpha",
        "C:/windows",
        "personal/alpha\x00",
        "personal/\x01alpha",
    ):
        assert normalize_project_id(invalid) is None, invalid


def test_get_rejects_traversal_absolute_backslash_and_nul(fake_workspace) -> None:
    registry = registry_for(fake_workspace)
    for bad in (
        "../outside",
        "personal/../../etc",
        "/etc/passwd",
        "personal/alpha/..",
        "personal//alpha",
        "personal/alpha/",
        "personal\\alpha",
        "personal/alpha\x00",
        "%2e%2e",
        "~",
        "",
    ):
        with pytest.raises(ProjectNotFound):
            registry.get(bad)

    with pytest.raises(ProjectNotFound):
        registry.resolve_path("personal/../../etc")


def test_exclusion_is_case_and_separator_tolerant_and_extra_config(fake_workspace) -> None:
    registry = registry_for(fake_workspace)
    assert registry.excluded_projects == ("z2/distributed-config",)
    for denied in (
        "z2/distributed-config",
        "z2/distributed-config/",
        "Z2/Distributed-Config",
        "z2\\distributed-config",
        " z2/distributed-config ",
    ):
        with pytest.raises(ProjectAccessDenied):
            registry.get(denied)

    config = replace(
        GatewayConfig(
            workspace_root=fake_workspace.root,
            projects_file=fake_workspace.projects_file,
        ),
        excluded_projects=(*DEFAULT_EXCLUDED_PROJECTS, "z2/beta"),
    )
    registry = ProjectRegistry(config)
    assert "z2/beta" not in {project.id for project in registry.list_projects()}
    with pytest.raises(ProjectAccessDenied):
        registry.get("z2/beta")
    with pytest.raises(ProjectAccessDenied):
        registry.get("z2/distributed-config")


def test_symlink_escape_and_alias_of_restricted_project_are_denied(fake_workspace) -> None:
    root = fake_workspace.root
    outside_repo = make_repo(fake_workspace.root.parent / "outside" / "repo")
    _symlink(outside_repo, root / "personal" / "escape")
    _symlink(root.parent / "missing-outside", root / "personal" / "broken")
    _symlink(fake_workspace.repos["z2/distributed-config"], root / "z2" / "dc-alias")
    _symlink(fake_workspace.repos["z2/distributed-config"], root / "personal" / "secret-alias")

    with fake_workspace.projects_file.open("a", encoding="utf-8") as handle:
        handle.write("\n## personal\n- `personal/listed-alias` — https://example.invalid/alias.git\n")
    _symlink(outside_repo, root / "personal" / "listed-alias")

    registry = registry_for(fake_workspace)
    ids = {project.id for project in registry.list_projects()}
    assert "personal/escape" not in ids
    assert "personal/broken" not in ids
    assert "personal/listed-alias" not in ids
    assert "z2/dc-alias" not in ids
    assert "personal/secret-alias" not in ids

    for denied in (
        "personal/escape",
        "personal/broken",
        "personal/listed-alias",
        "z2/dc-alias",
        "personal/secret-alias",
    ):
        with pytest.raises(ProjectAccessDenied):
            registry.get(denied)

    # A symlink that stays inside the workspace is allowed, but only exposes
    # the canonical target path.
    _symlink(fake_workspace.repos["z2/beta"], root / "personal" / "beta-link")
    registry.refresh()
    link = registry.get("personal/beta-link")
    assert link.discovered is True
    assert registry.resolve_path("personal/beta-link") == fake_workspace.repos["z2/beta"].resolve()


def test_refresh_adds_removes_and_is_idempotent(fake_workspace) -> None:
    registry = registry_for(fake_workspace)
    before = [project.id for project in registry.list_projects()]
    assert "personal/discovered" in before

    shutil.rmtree(fake_workspace.repos["personal/discovered"])
    delta = make_repo(fake_workspace.root / "personal" / "delta")
    with fake_workspace.projects_file.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n## personal\n"
            "- `personal/delta` — https://user:operator@example.com/example/delta.git\n"
        )

    registry.refresh()
    after = [project.id for project in registry.list_projects()]
    assert "personal/discovered" not in after
    assert "personal/delta" in after
    assert len(after) == len(set(after))
    assert before != after

    delta_project = registry.get("personal/delta")
    assert delta_project.discovered is False
    assert delta_project.remote == "https://github.com/example/delta.git"
    assert Path(delta_project.path) == delta
    with pytest.raises(ProjectNotFound):
        registry.get("personal/discovered")

    snapshot = [project.id for project in registry.list_projects()]
    registry.refresh()
    assert [project.id for project in registry.list_projects()] == snapshot


def test_nested_repo_is_not_a_first_level_project(fake_workspace) -> None:
    make_repo(fake_workspace.root / "personal" / "nested" / "deep")
    registry = registry_for(fake_workspace)
    ids = {project.id for project in registry.list_projects()}
    assert "personal/nested" not in ids
    assert "personal/deep" not in ids
    assert "personal/nested/deep" not in ids


def test_space_and_unicode_project_ids(fake_workspace) -> None:
    spaced = make_repo(fake_workspace.root / "personal" / "repo com espaço")
    unicode_repo = make_repo(fake_workspace.root / "personal" / "ação")
    with fake_workspace.projects_file.open("a", encoding="utf-8") as handle:
        handle.write(
            "\n## personal\n"
            "- `personal/repo com espaço` — https://user:operator@example.com/example/spaced.git\n"
            "- `personal/ação` – https://github.com/example/acao.git\n"
        )
    registry = registry_for(fake_workspace)
    assert registry.get("personal/repo com espaço").remote == (
        "https://github.com/example/spaced.git"
    )
    assert registry.get("personal/ação").remote == "https://github.com/example/acao.git"
    assert Path(registry.resolve_path("personal/repo com espaço")) == spaced.resolve()
    assert Path(registry.resolve_path("personal/ação")) == unicode_repo.resolve()


def test_repo_disappearing_after_list_returns_controlled_error(fake_workspace) -> None:
    registry = registry_for(fake_workspace)
    assert registry.get("z2/beta").id == "z2/beta"
    shutil.rmtree(fake_workspace.repos["z2/beta"])
    with pytest.raises(ProjectNotFound):
        registry.get("z2/beta")
    # Failure isolation: other projects remain readable.
    assert registry.get("personal/alpha").id == "personal/alpha"
    registry.refresh()
    assert registry.list_projects("z2") == []


def test_worktree_git_file_is_discovered(fake_workspace) -> None:
    main_repo = make_repo(fake_workspace.root / "personal" / "main-worktree")
    worktree = fake_workspace.root / "personal" / "linked-worktree"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(
        ["git", "-C", str(main_repo), "worktree", "add", "-q", "-b", "linked", str(worktree)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert (worktree / ".git").is_file()

    registry = registry_for(fake_workspace)
    project = registry.get("personal/linked-worktree")
    assert project.discovered is True
    assert registry.resolve_path(project.id) == worktree.resolve()


def test_bare_repo_without_dot_git_is_not_discovered(fake_workspace) -> None:
    bare = fake_workspace.root / "personal" / "bare.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", str(bare)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    registry = registry_for(fake_workspace)
    assert "personal/bare.git" not in {project.id for project in registry.list_projects()}
    with pytest.raises(ProjectNotFound):
        registry.get("personal/bare.git")


def test_registry_never_runs_git(fake_workspace, monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("ProjectRegistry must not run git")

    monkeypatch.setattr(subprocess, "run", forbidden)
    registry = registry_for(fake_workspace)
    assert registry.list_projects()
    registry.refresh()
    assert registry.get("personal/alpha").id == "personal/alpha"


def test_groups_include_infra_even_without_projects(fake_workspace) -> None:
    shutil.rmtree(fake_workspace.repos["infra/gamma"])
    registry = registry_for(fake_workspace)
    assert "infra" in WORKSPACE_GROUPS
    assert registry.list_projects("infra") == []
    assert "infra" in registry.groups()
