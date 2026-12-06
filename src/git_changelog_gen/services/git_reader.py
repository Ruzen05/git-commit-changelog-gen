"""Git subprocess wrapper and pure unified-diff parser (zero shell=True)."""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from git_changelog_gen.models import CommitRecord, DiffSummary, FileChange

_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"

_CONVENTIONAL_HEADER_RE = re.compile(
    r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)

_DIFF_HEADER_RE = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$')
_HUNK_HEADER_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?\s+@@(?:\s+(.*))?$")

_SYMBOL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Python definitions
    re.compile(r"^\s*(async\s+def\s+[A-Za-z_][A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\s*(def\s+[A-Za-z_][A-Za-z0-9_]*)\s*\("),
    re.compile(r"^\s*(class\s+[A-Za-z_][A-Za-z0-9_]*)\b"),
    # JavaScript / TypeScript definitions
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(async\s+function\s+[A-Za-z_$][A-Za-z0-9_$]*)\s*\("
    ),
    re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(function\s+[A-Za-z_$][A-Za-z0-9_$]*)\s*\("),
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>"
    ),
)

_GENERIC_TOP_DIRS = frozenset({"src", "lib", "app", "packages", "pkg"})


class GitCommandError(RuntimeError):
    """Raised when a Git subprocess exits with a non-zero status."""

    def __init__(self, args: Sequence[str], stderr: str, returncode: int) -> None:
        cmd = " ".join(["git", *args])
        detail = stderr.strip() or f"exit code {returncode}"
        super().__init__(f"Git command failed ({cmd}): {detail}")
        self.args_list = list(args)
        self.stderr = stderr
        self.returncode = returncode


def run_git(
    args: Sequence[str],
    *,
    repo_path: Path | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Execute a `git` command safely without a shell."""
    cmd = ["git", *args]
    result = subprocess.run(
        cmd,
        cwd=str(repo_path) if repo_path is not None else None,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        check=False,
    )
    if check and result.returncode != 0:
        raise GitCommandError(args, result.stderr, result.returncode)
    return result


def ensure_git_repo(repo_path: Path | None = None) -> Path:
    """Verify the target path is inside a Git working tree and return its root."""
    res = run_git(["rev-parse", "--show-toplevel"], repo_path=repo_path)
    return Path(res.stdout.strip())


def has_head_commit(repo_path: Path | None = None) -> bool:
    """Return True if the repository has at least one commit on HEAD."""
    res = run_git(["rev-parse", "--verify", "HEAD"], repo_path=repo_path, check=False)
    return res.returncode == 0


def get_latest_tag(repo_path: Path | None = None) -> str | None:
    """Return the most recent reachable Git tag, or None if no tags exist."""
    res = run_git(["describe", "--tags", "--abbrev=0"], repo_path=repo_path, check=False)
    tag = res.stdout.strip()
    return tag if res.returncode == 0 and tag else None


def _normalize_numstat_path(raw_path: str) -> str:
    """Resolve git numstat rename notation like `dir/{old => new}/file.py`."""
    if " => " not in raw_path:
        return raw_path
    if "{" in raw_path and "}" in raw_path:
        prefix, rest = raw_path.split("{", 1)
        mid, suffix = rest.split("}", 1)
        _, new_part = mid.split(" => ", 1)
        normalized = f"{prefix}{new_part}{suffix}".replace("//", "/")
        return normalized.lstrip("/")
    _, new_path = raw_path.split(" => ", 1)
    return new_path.strip()


def parse_numstat(numstat_text: str) -> dict[str, tuple[int, int]]:
    """Parse `git diff --numstat` output into `{path: (added, deleted)}`."""
    stats: dict[str, tuple[int, int]] = {}
    for line in numstat_text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added_str, deleted_str, raw_path = parts
        added = int(added_str) if added_str.isdigit() else 0
        deleted = int(deleted_str) if deleted_str.isdigit() else 0
        path = _normalize_numstat_path(raw_path.strip())
        stats[path] = (added, deleted)
    return stats


def extract_symbol_hints(lines: Sequence[str]) -> tuple[str, ...]:
    """Extract Python/JS/TS symbol hints (`def `, `async def `, `class `, `function `) from lines."""
    found: list[str] = []
    for raw_line in lines:
        for pattern in _SYMBOL_PATTERNS:
            match = pattern.match(raw_line)
            if match:
                hint = " ".join(match.group(1).split())
                if hint not in found:
                    found.append(hint)
                break
    return tuple(found)


def _scope_for_path(path: str) -> str:
    """Infer a concise Conventional Commit scope from a repository-relative path."""
    clean = path.replace("\\", "/").strip("/")
    if not clean:
        return "core"
    parts = clean.split("/")

    if parts[0] == ".github":
        return "ci"
    if parts[0] in {"docs", "doc"} or clean.lower().startswith("readme"):
        return "docs"
    if parts[0] in {"tests", "test"}:
        return "tests"

    if len(parts) == 1:
        filename = parts[0].lower()
        if filename in {"pyproject.toml", "setup.py", "setup.cfg", "uv.lock", "dockerfile"}:
            return "build"
        if filename.startswith("changelog"):
            return "docs"
        return Path(parts[0]).stem

    # Skip top-level container directories like `src/pkg_name/...`
    idx = 0
    if parts[0] in _GENERIC_TOP_DIRS and len(parts) >= 2:
        idx = 1
        # If `src/<package_name>/<subpackage>/file.py`, prefer `<subpackage>`
        if len(parts) >= 3 and not parts[2].endswith((".py", ".js", ".ts", ".md")):
            idx = 2
        elif len(parts) >= 3 and parts[1] not in {"tests", "docs"}:
            # e.g. `src/git_changelog_gen/cli.py` -> `cli`
            return Path(parts[2]).stem
    candidate = parts[idx]
    if "." in candidate and idx == len(parts) - 1:
        return Path(candidate).stem
    return candidate


def infer_scopes(file_paths: Sequence[str]) -> tuple[str, ...]:
    """Infer ordered unique scopes from changed file paths."""
    if not file_paths:
        return ()
    counts = Counter(_scope_for_path(p) for p in file_paths)
    ordered = [scope for scope, _ in counts.most_common()]
    return tuple(ordered)


def parse_unified_diff(
    diff_text: str,
    numstat_text: str = "",
    *,
    source_label: str = "staged",
) -> DiffSummary:
    """Parse unified diff output (and optional `--numstat`) into a structured DiffSummary."""
    numstats = parse_numstat(numstat_text)
    if not diff_text.strip() and not numstats:
        return DiffSummary(source_label=source_label)

    file_blocks: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    in_hunk = False

    def _start_block(old_path: str, new_path: str) -> dict[str, object]:
        return {
            "old_path": old_path,
            "path": new_path,
            "status": "modified",
            "added": 0,
            "deleted": 0,
            "code_lines": [],
        }

    for line in diff_text.splitlines():
        header_match = _DIFF_HEADER_RE.match(line)
        if header_match:
            if current is not None:
                file_blocks.append(current)
            old_p, new_p = header_match.group(1), header_match.group(2)
            current = _start_block(old_p, new_p)
            in_hunk = False
            continue

        if current is None:
            continue

        if line.startswith("new file mode"):
            current["status"] = "added"
            continue
        if line.startswith("deleted file mode"):
            current["status"] = "deleted"
            continue
        if line.startswith("rename from "):
            current["status"] = "renamed"
            current["old_path"] = line[len("rename from ") :].strip()
            continue
        if line.startswith("rename to "):
            current["status"] = "renamed"
            current["path"] = line[len("rename to ") :].strip()
            continue
        if line.startswith("--- ") or line.startswith("+++ "):
            in_hunk = False
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            in_hunk = True
            hunk_context = (hunk_match.group(1) or "").strip()
            if hunk_context:
                code_lines = current["code_lines"]
                assert isinstance(code_lines, list)
                code_lines.append(hunk_context)
            continue

        if in_hunk:
            code_lines = current["code_lines"]
            assert isinstance(code_lines, list)
            if line.startswith("+"):
                current["added"] = int(current["added"]) + 1  # type: ignore[arg-type]
                code_lines.append(line[1:])
            elif line.startswith("-"):
                current["deleted"] = int(current["deleted"]) + 1  # type: ignore[arg-type]
                code_lines.append(line[1:])
            elif line.startswith(" "):
                code_lines.append(line[1:])

    if current is not None:
        file_blocks.append(current)

    changes: list[FileChange] = []
    all_symbols: list[str] = []

    for block in file_blocks:
        path = str(block["path"])
        status = str(block["status"])
        old_path = str(block["old_path"]) if status == "renamed" else None
        added = int(block["added"])  # type: ignore[arg-type]
        deleted = int(block["deleted"])  # type: ignore[arg-type]
        if path in numstats:
            added, deleted = numstats[path]

        symbols = extract_symbol_hints(block["code_lines"])  # type: ignore[arg-type]
        for sym in symbols:
            if sym not in all_symbols:
                all_symbols.append(sym)

        changes.append(
            FileChange(
                path=path,
                status=status,
                added=added,
                deleted=deleted,
                old_path=old_path,
                symbols=symbols,
            )
        )

    # Fallback if only numstat was available (e.g. binary-only changes without diff headers)
    if not changes and numstats:
        for path, (added, deleted) in numstats.items():
            changes.append(FileChange(path=path, added=added, deleted=deleted))

    total_added = sum(c.added for c in changes)
    total_deleted = sum(c.deleted for c in changes)
    scopes = infer_scopes([c.path for c in changes])

    return DiffSummary(
        files=tuple(changes),
        total_added=total_added,
        total_deleted=total_deleted,
        scopes=scopes,
        symbol_hints=tuple(all_symbols),
        raw_diff=diff_text,
        source_label=source_label,
    )


def get_diff_summary(
    *,
    staged: bool = True,
    from_ref: str | None = None,
    to_ref: str | None = None,
    repo_path: Path | None = None,
) -> DiffSummary:
    """Inspect staged changes, working-tree changes, or a Git revision range."""
    ensure_git_repo(repo_path)

    if from_ref is not None:
        target = to_ref or "HEAD"
        diff_args = ["diff", from_ref, target]
        numstat_args = ["diff", "--numstat", from_ref, target]
        source_label = f"{from_ref}..{target}"
    elif staged:
        diff_args = ["diff", "--cached"]
        numstat_args = ["diff", "--cached", "--numstat"]
        source_label = "staged"
    elif has_head_commit(repo_path):
        diff_args = ["diff", "HEAD"]
        numstat_args = ["diff", "--numstat", "HEAD"]
        source_label = "all (HEAD vs working tree)"
    else:
        # Unborn repository: combine staged and unstaged diffs cleanly
        staged_diff = run_git(["diff", "--cached"], repo_path=repo_path).stdout
        unstaged_diff = run_git(["diff"], repo_path=repo_path).stdout
        staged_stat = run_git(["diff", "--cached", "--numstat"], repo_path=repo_path).stdout
        unstaged_stat = run_git(["diff", "--numstat"], repo_path=repo_path).stdout
        return parse_unified_diff(
            f"{staged_diff}\n{unstaged_diff}".strip(),
            f"{staged_stat}\n{unstaged_stat}".strip(),
            source_label="all (working tree)",
        )

    diff_text = run_git(diff_args, repo_path=repo_path).stdout
    numstat_text = run_git(numstat_args, repo_path=repo_path).stdout
    return parse_unified_diff(diff_text, numstat_text, source_label=source_label)


def parse_commit_record(
    sha: str,
    short_sha: str,
    author: str,
    committed_date: str,
    subject: str,
    body: str,
) -> CommitRecord:
    """Parse a raw commit entry into a structured Conventional Commit record."""
    match = _CONVENTIONAL_HEADER_RE.match(subject.strip())
    commit_type: str | None = None
    scope: str | None = None
    description = subject.strip()
    breaking = False
    breaking_description: str | None = None

    if match:
        commit_type = match.group("type").lower()
        scope = match.group("scope")
        if scope:
            scope = scope.strip()
        breaking = bool(match.group("bang"))
        description = match.group("desc").strip()

    for line in body.splitlines():
        if line.startswith("BREAKING CHANGE:") or line.startswith("BREAKING-CHANGE:"):
            breaking = True
            breaking_description = line.split(":", 1)[1].strip() or description
            break

    return CommitRecord(
        sha=sha,
        short_sha=short_sha,
        author=author,
        committed_date=committed_date,
        subject=subject.strip(),
        body=body.strip(),
        commit_type=commit_type,
        scope=scope,
        description=description,
        breaking=breaking,
        breaking_description=breaking_description,
    )


def read_commit_log(
    *,
    from_ref: str | None = None,
    to_ref: str = "HEAD",
    repo_path: Path | None = None,
) -> list[CommitRecord]:
    """Read and parse commits from `git log` over the given revision range."""
    ensure_git_repo(repo_path)
    if not has_head_commit(repo_path):
        return []

    rev_range = f"{from_ref}..{to_ref}" if from_ref else to_ref
    fmt = f"%H{_FIELD_SEP}%h{_FIELD_SEP}%an{_FIELD_SEP}%cs{_FIELD_SEP}%s{_FIELD_SEP}%b{_RECORD_SEP}"
    res = run_git(["log", rev_range, f"--format={fmt}"], repo_path=repo_path)

    records: list[CommitRecord] = []
    for raw_record in res.stdout.split(_RECORD_SEP):
        raw_record = raw_record.strip("\r\n")
        if not raw_record.strip():
            continue
        fields = raw_record.split(_FIELD_SEP)
        if len(fields) < 6:
            continue
        sha, short_sha, author, committed_date, subject, body = (
            fields[0].strip(),
            fields[1].strip(),
            fields[2].strip(),
            fields[3].strip(),
            fields[4].strip(),
            fields[5].strip(),
        )
        records.append(
            parse_commit_record(
                sha=sha,
                short_sha=short_sha,
                author=author,
                committed_date=committed_date,
                subject=subject,
                body=body,
            )
        )
    return records


def apply_commit(
    message: str,
    *,
    stage_all: bool = False,
    repo_path: Path | None = None,
) -> str:
    """Create a Git commit with the given message and return the resulting commit summary."""
    ensure_git_repo(repo_path)
    if stage_all:
        run_git(["add", "-A"], repo_path=repo_path)
    res = run_git(
        ["commit", "-F", "-"],
        repo_path=repo_path,
        input_text=message,
    )
    return res.stdout.strip() or res.stderr.strip()
