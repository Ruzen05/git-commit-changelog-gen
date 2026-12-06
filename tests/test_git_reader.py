"""Integration and unit tests for Git subprocess inspection and unified diff parsing."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from git_changelog_gen.services.git_reader import (
    GitCommandError,
    apply_commit,
    get_diff_summary,
    get_latest_tag,
    parse_unified_diff,
    read_commit_log,
    run_git,
)


def _init_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test Author"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    return path


def test_real_git_staged_and_unstaged_diff(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    auth_file = repo / "src" / "myapp" / "auth" / "tokens.py"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(
        "class TokenManager:\n"
        "    def issue_token(self, user_id: str) -> str:\n"
        "        return user_id\n\n"
        "async def refresh_token(token: str) -> str:\n"
        "    return token\n",
        encoding="utf-8",
    )

    js_file = repo / "src" / "myapp" / "frontend" / "client.js"
    js_file.parent.mkdir(parents=True)
    js_file.write_text(
        "export function fetchSession(id) {\n  return id;\n}\n",
        encoding="utf-8",
    )

    run_git(["add", "."], repo_path=repo)

    staged_summary = get_diff_summary(staged=True, repo_path=repo)
    assert not staged_summary.is_empty
    assert staged_summary.source_label == "staged"
    assert len(staged_summary.files) == 2
    assert staged_summary.total_added == 9
    assert staged_summary.total_deleted == 0
    assert all(f.status == "added" for f in staged_summary.files)
    assert "class TokenManager" in staged_summary.symbol_hints
    assert "def issue_token" in staged_summary.symbol_hints
    assert "async def refresh_token" in staged_summary.symbol_hints
    assert "function fetchSession" in staged_summary.symbol_hints
    assert "auth" in staged_summary.scopes
    assert "frontend" in staged_summary.scopes

    apply_commit("feat(auth): add token manager and client helper", repo_path=repo)

    # After committing, staged diff should be empty
    assert get_diff_summary(staged=True, repo_path=repo).is_empty

    # Unstaged modification should appear under staged=False (--all)
    auth_file.write_text(
        "class TokenManager:\n"
        "    def issue_token(self, user_id: str) -> str:\n"
        "        return f'tok_{user_id}'\n\n"
        "async def refresh_token(token: str) -> str:\n"
        "    return token\n",
        encoding="utf-8",
    )
    all_summary = get_diff_summary(staged=False, repo_path=repo)
    assert not all_summary.is_empty
    assert len(all_summary.files) == 1
    assert all_summary.files[0].added == 1
    assert all_summary.files[0].deleted == 1


def test_real_git_log_and_tag_range(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    readme = repo / "README.md"
    readme.write_text("# Demo\n", encoding="utf-8")
    run_git(["add", "README.md"], repo_path=repo)
    apply_commit("docs: add initial readme", repo_path=repo)
    run_git(["tag", "v0.1.0"], repo_path=repo)

    assert get_latest_tag(repo) == "v0.1.0"

    app_py = repo / "app.py"
    app_py.write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    run_git(["add", "app.py"], repo_path=repo)
    apply_commit("feat(core): add greet helper", repo_path=repo)

    app_py.write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    run_git(["add", "app.py"], repo_path=repo)
    apply_commit(
        "feat(core)!: require name parameter in greet\n\n"
        "BREAKING CHANGE: greet() now requires a name argument.",
        repo_path=repo,
    )

    commits = read_commit_log(from_ref="v0.1.0", to_ref="HEAD", repo_path=repo)
    assert len(commits) == 2
    assert commits[0].commit_type == "feat"
    assert commits[0].scope == "core"
    assert commits[0].breaking is True
    assert commits[0].breaking_description == "greet() now requires a name argument."
    assert commits[1].description == "add greet helper"

    range_diff = get_diff_summary(from_ref="v0.1.0", to_ref="HEAD", repo_path=repo)
    assert range_diff.file_paths == ["app.py"]
    assert range_diff.total_added == 2


def test_parse_unified_diff_rename_and_non_repo(tmp_path: Path) -> None:
    diff_text = (
        "diff --git a/src/old_mod.py b/src/new_mod.py\n"
        "similarity index 90%\n"
        "rename from src/old_mod.py\n"
        "rename to src/new_mod.py\n"
        "--- a/src/old_mod.py\n"
        "+++ b/src/new_mod.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def old_fn():\n"
        "+def new_fn():\n"
        "     return 1\n"
    )
    numstat = "1\t1\tsrc/{old_mod.py => new_mod.py}\n"
    summary = parse_unified_diff(diff_text, numstat)
    assert len(summary.files) == 1
    assert summary.files[0].status == "renamed"
    assert summary.files[0].old_path == "src/old_mod.py"
    assert summary.files[0].path == "src/new_mod.py"
    assert summary.files[0].added == 1
    assert summary.files[0].deleted == 1

    with pytest.raises(GitCommandError):
        get_diff_summary(repo_path=tmp_path)
