"""Typed domain models for diffs, commit suggestions, and changelog releases."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class FileChange:
    """Metadata and statistics for a single changed file in a Git diff."""

    path: str
    status: str = "modified"  # added | modified | deleted | renamed
    added: int = 0
    deleted: int = 0
    old_path: str | None = None
    symbols: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DiffSummary:
    """Structured summary parsed from a unified Git diff."""

    files: tuple[FileChange, ...] = ()
    total_added: int = 0
    total_deleted: int = 0
    scopes: tuple[str, ...] = ()
    symbol_hints: tuple[str, ...] = ()
    raw_diff: str = ""
    source_label: str = "staged"

    @property
    def is_empty(self) -> bool:
        """Return True when no changed files or diff content are present."""
        return not self.files and not self.raw_diff.strip()

    @property
    def primary_scope(self) -> str | None:
        """Return the most prominent inferred scope, if any."""
        return self.scopes[0] if self.scopes else None

    @property
    def file_paths(self) -> list[str]:
        """Return the list of changed file paths."""
        return [f.path for f in self.files]


@dataclass(frozen=True, slots=True)
class CommitSuggestion:
    """Conventional Commit suggestion generated from a diff."""

    commit_type: str
    subject: str
    scope: str | None = None
    body: tuple[str, ...] = ()
    breaking_change: bool = False
    breaking_description: str | None = None
    provider: str = "heuristic"

    @property
    def header(self) -> str:
        """Format the Conventional Commit header line."""
        bang = "!" if self.breaking_change else ""
        if self.scope:
            return f"{self.commit_type}({self.scope}){bang}: {self.subject}"
        return f"{self.commit_type}{bang}: {self.subject}"

    def format_message(self) -> str:
        """Render the complete Conventional Commit message including body and breaking footer."""
        parts = [self.header]
        if self.body:
            bullet_lines = [line if line.startswith("- ") else f"- {line}" for line in self.body]
            parts.append("\n".join(bullet_lines))
        if self.breaking_change and self.breaking_description:
            parts.append(f"BREAKING CHANGE: {self.breaking_description}")
        return "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class CommitRecord:
    """Parsed commit entry retrieved from `git log`."""

    sha: str
    short_sha: str
    author: str
    committed_date: str
    subject: str
    body: str = ""
    commit_type: str | None = None
    scope: str | None = None
    description: str = ""
    breaking: bool = False
    breaking_description: str | None = None


@dataclass(frozen=True, slots=True)
class ChangelogRelease:
    """Structured release notes formatted according to Keep a Changelog."""

    version: str
    release_date: str = field(default_factory=lambda: date.today().isoformat())
    sections: dict[str, list[str]] = field(default_factory=dict)
    from_ref: str | None = None
    to_ref: str = "HEAD"
    commit_count: int = 0

    SECTION_ORDER: tuple[str, ...] = (
        "Breaking Changes",
        "Added / Features",
        "Fixed",
        "Documentation",
        "Refactors & Chore",
        "Tests",
    )

    def to_markdown(self) -> str:
        """Render this release section as Keep a Changelog Markdown."""
        heading = (
            f"## [{self.version}]"
            if self.version.lower() == "unreleased"
            else f"## [{self.version}] - {self.release_date}"
        )
        lines: list[str] = [heading]

        ordered_keys = [name for name in self.SECTION_ORDER if self.sections.get(name)]
        extra_keys = [
            name
            for name in self.sections
            if name not in self.SECTION_ORDER and self.sections.get(name)
        ]

        if not ordered_keys and not extra_keys:
            lines.append("")
            lines.append("### Refactors & Chore")
            lines.append("- Maintenance and repository updates.")
            return "\n".join(lines) + "\n"

        for section_name in [*ordered_keys, *extra_keys]:
            items = self.sections[section_name]
            lines.append("")
            lines.append(f"### {section_name}")
            for item in items:
                lines.append(f"- {item}")

        return "\n".join(lines) + "\n"
