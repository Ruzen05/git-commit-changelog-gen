"""Keep a Changelog release note generator and CHANGELOG.md updater."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import httpx

from git_changelog_gen.config import AppConfig
from git_changelog_gen.models import ChangelogRelease, CommitRecord, DiffSummary
from git_changelog_gen.services.commit_gen import generate_commit_heuristic
from git_changelog_gen.services.llm_client import LLMClient, LLMProviderError, parse_json_response

SECTION_BREAKING = "Breaking Changes"
SECTION_ADDED = "Added / Features"
SECTION_FIXED = "Fixed"
SECTION_DOCS = "Documentation"
SECTION_REFACTOR_CHORE = "Refactors & Chore"
SECTION_TESTS = "Tests"

_TYPE_TO_SECTION: dict[str, str] = {
    "feat": SECTION_ADDED,
    "fix": SECTION_FIXED,
    "docs": SECTION_DOCS,
    "test": SECTION_TESTS,
    "refactor": SECTION_REFACTOR_CHORE,
    "chore": SECTION_REFACTOR_CHORE,
    "build": SECTION_REFACTOR_CHORE,
    "ci": SECTION_REFACTOR_CHORE,
    "perf": SECTION_ADDED,
    "style": SECTION_REFACTOR_CHORE,
}

_DEFAULT_HEADER = """# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
"""


def _classify_non_conventional_subject(subject: str) -> str:
    lower = subject.strip().lower()
    if lower.startswith(("add ", "implement ", "support ", "create ", "introduce ", "feat")):
        return SECTION_ADDED
    if lower.startswith(("fix ", "resolve ", "patch ", "hotfix ", "bugfix ", "correct ")):
        return SECTION_FIXED
    if lower.startswith(("doc", "docs", "readme", "update readme", "update docs")):
        return SECTION_DOCS
    if lower.startswith(("test", "tests", "add test", "add unit test")):
        return SECTION_TESTS
    return SECTION_REFACTOR_CHORE


def _format_commit_entry(commit: CommitRecord) -> str:
    desc = commit.description or commit.subject
    if desc:
        desc = desc[0].upper() + desc[1:] if len(desc) > 1 else desc.upper()
    if commit.scope:
        return f"**{commit.scope}**: {desc} (`{commit.short_sha}`)"
    return f"{desc} (`{commit.short_sha}`)"


def group_commits_to_sections(commits: Sequence[CommitRecord]) -> dict[str, list[str]]:
    """Group commit records into ordered Keep a Changelog sections."""
    sections: dict[str, list[str]] = {
        SECTION_BREAKING: [],
        SECTION_ADDED: [],
        SECTION_FIXED: [],
        SECTION_DOCS: [],
        SECTION_REFACTOR_CHORE: [],
        SECTION_TESTS: [],
    }

    for commit in commits:
        if commit.breaking:
            detail = commit.breaking_description or commit.description or commit.subject
            if detail:
                detail = detail[0].upper() + detail[1:] if len(detail) > 1 else detail.upper()
            prefix = f"**{commit.scope}**: " if commit.scope else ""
            sections[SECTION_BREAKING].append(f"{prefix}{detail} (`{commit.short_sha}`)")
            continue

        section = (
            _TYPE_TO_SECTION.get(commit.commit_type, SECTION_REFACTOR_CHORE)
            if commit.commit_type
            else _classify_non_conventional_subject(commit.subject)
        )
        sections[section].append(_format_commit_entry(commit))

    return {name: items for name, items in sections.items() if items}


def generate_changelog(
    commits: Sequence[CommitRecord],
    *,
    version: str,
    release_date: str | None = None,
    from_ref: str | None = None,
    to_ref: str = "HEAD",
    config: AppConfig | None = None,
    transport: httpx.BaseTransport | None = None,
    fallback_on_error: bool | None = None,
) -> ChangelogRelease:
    """Build a Keep a Changelog release from a sequence of CommitRecords."""
    resolved_date = release_date or date.today().isoformat()
    grouped = group_commits_to_sections(commits)

    cfg = config or AppConfig.from_env()
    resolved = cfg.resolve_provider()
    if resolved == "heuristic" or not commits:
        return ChangelogRelease(
            version=version,
            release_date=resolved_date,
            sections=grouped,
            from_ref=from_ref,
            to_ref=to_ref,
            commit_count=len(commits),
        )

    should_fallback = cfg.llm_provider == "auto" if fallback_on_error is None else fallback_on_error

    system_prompt = (
        "You are a release manager writing Keep a Changelog Markdown entries.\n"
        "Given git commits, output ONLY a JSON object mapping section names to arrays of concise bullet strings.\n"
        "Allowed section keys:\n"
        '  "Breaking Changes", "Added / Features", "Fixed", "Documentation", "Refactors & Chore", "Tests".\n'
        "Preserve short commit SHAs in parentheses like (`abc1234`) when present."
    )
    commit_lines = "\n".join(
        f"- {c.short_sha}: {c.subject}"
        + (f" | BREAKING: {c.breaking_description}" if c.breaking else "")
        for c in commits
    )
    user_prompt = f"Release version: {version}\nCommits:\n{commit_lines}"

    client = LLMClient(cfg, transport=transport)
    try:
        raw_text = client.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            provider=resolved,
        )
        data = parse_json_response(raw_text)
    except LLMProviderError:
        if should_fallback:
            return ChangelogRelease(
                version=version,
                release_date=resolved_date,
                sections=grouped,
                from_ref=from_ref,
                to_ref=to_ref,
                commit_count=len(commits),
            )
        raise

    valid_sections = set(ChangelogRelease.SECTION_ORDER)
    llm_sections: dict[str, list[str]] = {}
    for key, value in data.items():
        if key in valid_sections and isinstance(value, list):
            cleaned = [
                str(item).strip().lstrip("- ").strip() for item in value if str(item).strip()
            ]
            if cleaned:
                llm_sections[key] = cleaned

    return ChangelogRelease(
        version=version,
        release_date=resolved_date,
        sections=llm_sections or grouped,
        from_ref=from_ref,
        to_ref=to_ref,
        commit_count=len(commits),
    )


def generate_changelog_from_diff(
    diff: DiffSummary,
    *,
    version: str,
    release_date: str | None = None,
    from_ref: str | None = None,
    to_ref: str = "HEAD",
) -> ChangelogRelease:
    """Create a ChangelogRelease directly from a DiffSummary when no commit log is used."""
    if diff.is_empty:
        raise ValueError("Cannot generate changelog from an empty diff.")

    suggestion = generate_commit_heuristic(diff)
    synthetic = CommitRecord(
        sha="0000000",
        short_sha="working",
        author="local",
        committed_date=release_date or date.today().isoformat(),
        subject=suggestion.header,
        body="\n".join(suggestion.body),
        commit_type=suggestion.commit_type,
        scope=suggestion.scope,
        description=suggestion.subject,
        breaking=suggestion.breaking_change,
        breaking_description=suggestion.breaking_description,
    )
    sections = group_commits_to_sections([synthetic])
    return ChangelogRelease(
        version=version,
        release_date=release_date or date.today().isoformat(),
        sections=sections,
        from_ref=from_ref,
        to_ref=to_ref,
        commit_count=1,
    )


def prepend_changelog(changelog_path: Path, release: ChangelogRelease) -> str:
    """Prepend (or replace existing matching version) a release block in `CHANGELOG.md`."""
    release_md = release.to_markdown().strip() + "\n"

    if not changelog_path.exists():
        content = f"{_DEFAULT_HEADER.rstrip()}\n\n{release_md}"
        changelog_path.write_text(content, encoding="utf-8")
        return content

    existing = changelog_path.read_text(encoding="utf-8")
    if not existing.strip():
        content = f"{_DEFAULT_HEADER.rstrip()}\n\n{release_md}"
        changelog_path.write_text(content, encoding="utf-8")
        return content

    # Replace matching version section if it already exists for idempotent updates
    escaped_version = re.escape(release.version)
    existing_section_re = re.compile(
        rf"^## \[{escaped_version}\][^\n]*\n.*?(?=^## \[|\Z)",
        flags=re.MULTILINE | re.DOTALL,
    )
    if existing_section_re.search(existing):
        updated = existing_section_re.sub(release_md + "\n", existing, count=1)
        updated = re.sub(r"\n{3,}", "\n\n", updated).rstrip() + "\n"
        changelog_path.write_text(updated, encoding="utf-8")
        return updated

    first_heading_match = re.search(r"^## \[", existing, flags=re.MULTILINE)
    if first_heading_match:
        idx = first_heading_match.start()
        prefix = existing[:idx].rstrip()
        suffix = existing[idx:].lstrip()
        updated = f"{prefix}\n\n{release_md}\n{suffix}"
    else:
        updated = f"{existing.rstrip()}\n\n{release_md}"

    updated = re.sub(r"\n{3,}", "\n\n", updated).rstrip() + "\n"
    changelog_path.write_text(updated, encoding="utf-8")
    return updated
