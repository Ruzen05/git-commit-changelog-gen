"""Tests for commit heuristics, breaking change detection, changelogs, LLM mocks, and CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from git_changelog_gen.cli import app
from git_changelog_gen.config import AppConfig
from git_changelog_gen.models import CommitRecord
from git_changelog_gen.services.changelog_gen import (
    generate_changelog,
    generate_changelog_from_diff,
    prepend_changelog,
)
from git_changelog_gen.services.commit_gen import (
    generate_commit_heuristic,
    generate_commit_suggestion,
)
from git_changelog_gen.services.git_reader import parse_unified_diff
from git_changelog_gen.services.llm_client import LLMProviderError


@pytest.mark.parametrize(
    ("path", "diff_body", "status", "expected_type"),
    [
        (
            "src/pkg/billing/invoice.py",
            "new file mode 100644\n--- /dev/null\n+++ b/src/pkg/billing/invoice.py\n@@ -0,0 +1,2 @@\n+def create_invoice():\n+    return {}\n",
            "added",
            "feat",
        ),
        (
            "src/pkg/parser.py",
            "--- a/src/pkg/parser.py\n+++ b/src/pkg/parser.py\n@@ -10,2 +10,4 @@\n-    return raw.strip()\n+    if raw is None:\n+        raise ValueError('fix null input error')\n+    return raw.strip()\n",
            "modified",
            "fix",
        ),
        (
            "docs/usage.md",
            "--- a/docs/usage.md\n+++ b/docs/usage.md\n@@ -1 +1,2 @@\n # Usage\n+Added CLI flags.\n",
            "modified",
            "docs",
        ),
        (
            "tests/test_parser.py",
            "new file mode 100644\n--- /dev/null\n+++ b/tests/test_parser.py\n@@ -0,0 +1,2 @@\n+def test_ok():\n+    assert True\n",
            "added",
            "test",
        ),
        (
            "src/pkg/helpers.py",
            "--- a/src/pkg/helpers.py\n+++ b/src/pkg/helpers.py\n@@ -1,3 +1,3 @@\n-# old\n-def _helper(x):\n-    return x\n+# refactor simplify helper\n+def _helper(val):\n+    return val\n",
            "modified",
            "refactor",
        ),
        (
            "pyproject.toml",
            "--- a/pyproject.toml\n+++ b/pyproject.toml\n@@ -1 +1 @@\n-version = '0.1.0'\n+version = '0.2.0'\n",
            "modified",
            "build",
        ),
        (
            ".github/workflows/ci.yml",
            "--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1,2 @@\n name: CI\n+on: [push]\n",
            "modified",
            "ci",
        ),
        (
            ".gitignore",
            "--- a/.gitignore\n+++ b/.gitignore\n@@ -1 +1,2 @@\n .venv/\n+.ruff_cache/\n",
            "modified",
            "chore",
        ),
    ],
)
def test_heuristic_commit_classification(
    path: str,
    diff_body: str,
    status: str,
    expected_type: str,
) -> None:
    diff_text = f"diff --git a/{path} b/{path}\n{diff_body}"
    summary = parse_unified_diff(diff_text)
    assert summary.files[0].status == status
    suggestion = generate_commit_heuristic(summary)
    assert suggestion.commit_type == expected_type
    assert suggestion.provider == "heuristic"
    assert len(suggestion.subject) <= 72
    assert suggestion.format_message().startswith(expected_type)


def test_breaking_change_detection_signature_and_marker() -> None:
    sig_diff = parse_unified_diff(
        "diff --git a/src/pkg/client.py b/src/pkg/client.py\n"
        "--- a/src/pkg/client.py\n"
        "+++ b/src/pkg/client.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-def send_request(url):\n"
        "+def send_request(url, api_key):\n"
        "     return url\n"
    )
    suggestion = generate_commit_heuristic(sig_diff)
    assert suggestion.breaking_change is True
    assert "!:" in suggestion.header
    assert "BREAKING CHANGE:" in suggestion.format_message()

    marker_diff = parse_unified_diff(
        "diff --git a/src/pkg/config.py b/src/pkg/config.py\n"
        "--- a/src/pkg/config.py\n"
        "+++ b/src/pkg/config.py\n"
        "@@ -1 +1,2 @@\n"
        "+# BREAKING CHANGE: dropped legacy YAML loader\n"
        "+TIMEOUT = 10\n"
    )
    marker_suggestion = generate_commit_heuristic(marker_diff)
    assert marker_suggestion.breaking_change is True
    assert "dropped legacy YAML loader" in (marker_suggestion.breaking_description or "")


def test_changelog_grouping_and_prepend(tmp_path: Path) -> None:
    commits = [
        CommitRecord(
            "1111111",
            "1111111",
            "Dev",
            "2026-12-01",
            "feat(cli): add inspect-diff",
            "",
            "feat",
            "cli",
            "add inspect-diff",
        ),
        CommitRecord(
            "2222222",
            "2222222",
            "Dev",
            "2026-12-01",
            "fix(git): handle unborn HEAD",
            "",
            "fix",
            "git",
            "handle unborn HEAD",
        ),
        CommitRecord(
            "3333333",
            "3333333",
            "Dev",
            "2026-12-01",
            "docs: add quickstart guide",
            "",
            "docs",
            None,
            "add quickstart guide",
        ),
        CommitRecord(
            "4444444",
            "4444444",
            "Dev",
            "2026-12-01",
            "test(cli): cover apply flag",
            "",
            "test",
            "cli",
            "cover apply flag",
        ),
        CommitRecord(
            "5555555",
            "5555555",
            "Dev",
            "2026-12-01",
            "refactor(core): simplify parser",
            "",
            "refactor",
            "core",
            "simplify parser",
        ),
        CommitRecord(
            "6666666",
            "6666666",
            "Dev",
            "2026-12-01",
            "feat(api)!: drop v1 endpoint",
            "BREAKING CHANGE: removed v1 HTTP route",
            "feat",
            "api",
            "drop v1 endpoint",
            True,
            "removed v1 HTTP route",
        ),
        CommitRecord(
            "7777777",
            "7777777",
            "Dev",
            "2026-12-01",
            "Add retry backoff",
            "",
            None,
            None,
            "Add retry backoff",
        ),
    ]

    release = generate_changelog(
        commits,
        version="0.2.0",
        release_date="2026-12-06",
        config=AppConfig(llm_provider="heuristic"),
    )
    md = release.to_markdown()
    assert "## [0.2.0] - 2026-12-06" in md
    assert "### Breaking Changes" in md
    assert "### Added / Features" in md
    assert "### Fixed" in md
    assert "### Documentation" in md
    assert "### Refactors & Chore" in md
    assert "### Tests" in md
    assert "Add retry backoff (`7777777`)" in md

    changelog_path = tmp_path / "CHANGELOG.md"
    first_content = prepend_changelog(changelog_path, release)
    assert "# Changelog" in first_content
    assert "## [0.2.0] - 2026-12-06" in first_content

    newer_release = generate_changelog(
        [commits[0]],
        version="0.3.0",
        release_date="2026-12-10",
        config=AppConfig(llm_provider="heuristic"),
    )
    second_content = prepend_changelog(changelog_path, newer_release)
    assert second_content.index("## [0.3.0]") < second_content.index("## [0.2.0]")

    # Idempotent update of existing version
    updated_030 = generate_changelog(
        [commits[1]],
        version="0.3.0",
        release_date="2026-12-11",
        config=AppConfig(llm_provider="heuristic"),
    )
    third_content = prepend_changelog(changelog_path, updated_030)
    assert third_content.count("## [0.3.0]") == 1
    assert "2026-12-11" in third_content


def test_generate_changelog_from_diff() -> None:
    diff = parse_unified_diff(
        "diff --git a/src/mod.py b/src/mod.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/src/mod.py\n"
        "@@ -0,0 +1 @@\n"
        "+def run(): pass\n"
    )
    release = generate_changelog_from_diff(diff, version="0.1.1", release_date="2026-12-06")
    assert "### Added / Features" in release.to_markdown()


def test_mocked_ollama_gemini_and_openai_providers() -> None:
    diff = parse_unified_diff(
        "diff --git a/src/service.py b/src/service.py\n"
        "--- a/src/service.py\n"
        "+++ b/src/service.py\n"
        "@@ -1 +1,2 @@\n"
        " def work():\n"
        "+    return 42\n"
    )

    # 1. Ollama MockTransport
    def ollama_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload["model"] == "llama3.2"
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "type": "feat",
                            "scope": "service",
                            "subject": "return answer from work",
                            "body": ["Updated work() return value"],
                            "breaking_change": False,
                            "breaking_description": None,
                        }
                    )
                }
            },
        )

    ollama_cfg = AppConfig(llm_provider="ollama")
    ollama_res = generate_commit_suggestion(
        diff,
        config=ollama_cfg,
        transport=httpx.MockTransport(ollama_handler),
    )
    assert ollama_res.provider == "ollama"
    assert ollama_res.header == "feat(service): return answer from work"

    # 2. Gemini MockTransport
    def gemini_handler(request: httpx.Request) -> httpx.Response:
        assert "generateContent" in request.url.path
        assert request.url.params.get("key") == "gem-secret"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "type": "fix",
                                            "scope": "service",
                                            "subject": "return expected integer in work",
                                            "body": ["Ensure work returns 42"],
                                            "breaking_change": False,
                                            "breaking_description": None,
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    gemini_cfg = AppConfig(llm_provider="gemini", gemini_api_key="gem-secret")
    gemini_res = generate_commit_suggestion(
        diff,
        config=gemini_cfg,
        transport=httpx.MockTransport(gemini_handler),
    )
    assert gemini_res.provider == "gemini"
    assert gemini_res.header == "fix(service): return expected integer in work"

    # 3. OpenAI-compatible MockTransport
    def openai_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers.get("Authorization") == "Bearer sk-test"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "type": "refactor",
                                    "scope": "core",
                                    "subject": "simplify work return path",
                                    "body": ["Return constant directly"],
                                    "breaking_change": True,
                                    "breaking_description": "work() no longer returns None",
                                }
                            )
                        }
                    }
                ]
            },
        )

    openai_cfg = AppConfig(llm_provider="openai", openai_api_key="sk-test")
    openai_res = generate_commit_suggestion(
        diff,
        config=openai_cfg,
        transport=httpx.MockTransport(openai_handler),
    )
    assert openai_res.provider == "openai"
    assert openai_res.breaking_change is True
    assert openai_res.header == "refactor(core)!: simplify work return path"

    # 4. Error handling: explicit fails, auto falls back to heuristic
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "server error"})

    with pytest.raises(LLMProviderError):
        generate_commit_suggestion(
            diff,
            config=openai_cfg,
            transport=httpx.MockTransport(error_handler),
        )

    auto_cfg = AppConfig(llm_provider="auto", openai_api_key="sk-test")
    fallback_res = generate_commit_suggestion(
        diff,
        config=auto_cfg,
        transport=httpx.MockTransport(error_handler),
    )
    assert fallback_res.provider == "heuristic"


def test_cli_commit_inspect_and_changelog(tmp_path: Path) -> None:
    runner = CliRunner()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "CLI User"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.email", "cli@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    feature = repo / "src" / "demo" / "calc.py"
    feature.parent.mkdir(parents=True)
    feature.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)

    inspect_res = runner.invoke(app, ["inspect-diff", "--staged", "--repo", str(repo)])
    assert inspect_res.exit_code == 0
    assert "calc.py" in inspect_res.stdout
    assert "def add" in inspect_res.stdout

    commit_res = runner.invoke(
        app,
        ["commit", "--staged", "--provider", "heuristic", "--apply", "--repo", str(repo)],
    )
    assert commit_res.exit_code == 0
    assert "Suggested Commit" in commit_res.stdout
    assert "Committed:" in commit_res.stdout

    log_out = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert log_out.startswith("feat")

    changelog_file = repo / "CHANGELOG.md"
    changelog_res = runner.invoke(
        app,
        [
            "changelog",
            "--version",
            "0.2.0",
            "--write",
            "--provider",
            "heuristic",
            "--repo",
            str(repo),
        ],
    )
    assert changelog_res.exit_code == 0
    assert changelog_file.exists()
    content = changelog_file.read_text(encoding="utf-8")
    assert "## [0.2.0]" in content
    assert "### Added / Features" in content
