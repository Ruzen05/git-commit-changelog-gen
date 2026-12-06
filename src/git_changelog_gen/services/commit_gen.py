"""Conventional Commit generation via LLM providers or deterministic diff heuristics."""

from __future__ import annotations

import re
from pathlib import Path

import httpx

from git_changelog_gen.config import AppConfig
from git_changelog_gen.models import CommitSuggestion, DiffSummary, FileChange
from git_changelog_gen.services.llm_client import LLMClient, LLMProviderError, parse_json_response

ALLOWED_TYPES: frozenset[str] = frozenset(
    {"feat", "fix", "docs", "test", "refactor", "build", "ci", "chore", "perf", "style"}
)

_DOC_EXTENSIONS = frozenset({".md", ".rst", ".txt", ".adoc"})
_CODE_EXTENSIONS = frozenset({".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".rb"})
_BUILD_FILENAMES = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "uv.lock",
        "poetry.lock",
        "requirements.txt",
        "dockerfile",
        "makefile",
        "package.json",
        "package-lock.json",
        "cargo.toml",
    }
)
_CHORE_FILENAMES = frozenset(
    {".gitignore", ".gitattributes", ".env.example", ".editorconfig", ".pre-commit-config.yaml"}
)

_PY_DEF_RE = re.compile(r"^(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)")
_PY_CLASS_RE = re.compile(r"^class\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_JS_DEF_RE = re.compile(
    r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)"
)

_FIX_KEYWORDS = (
    "fix",
    "bug",
    "error",
    "exception",
    "fallback",
    "guard",
    "typo",
    "crash",
    "hotfix",
    "resolve",
    "invalid",
    "null",
    "none",
)

_REFACTOR_KEYWORDS = (
    "refactor",
    "rename",
    "cleanup",
    "clean up",
    "simplify",
    "extract",
    "reorganize",
    "typing",
    "type hint",
)


def _is_test_path(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    name = Path(norm).name
    return (
        norm.startswith("tests/")
        or norm.startswith("test/")
        or "/tests/" in norm
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )


def _is_doc_path(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    p = Path(norm)
    return (
        norm.startswith("docs/")
        or norm.startswith("doc/")
        or p.suffix in _DOC_EXTENSIONS
        or p.name.startswith("readme")
        or p.name.startswith("changelog")
        or p.name == "contributing.md"
    )


def _is_ci_path(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    return (
        norm.startswith(".github/workflows/")
        or norm.startswith(".circleci/")
        or Path(norm).name in {".gitlab-ci.yml", "jenkinsfile", ".travis.yml"}
    )


def _is_build_path(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    name = Path(norm).name
    return name in _BUILD_FILENAMES or norm.startswith("docker/")


def _is_chore_path(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    return Path(norm).name in _CHORE_FILENAMES


def _is_code_path(path: str) -> bool:
    return Path(path).suffix.lower() in _CODE_EXTENSIONS and not _is_test_path(path)


def _detect_breaking_change(diff: DiffSummary) -> tuple[bool, str | None]:
    """Inspect diff headers and hunks for breaking API or behavioral changes."""
    added_lines: list[str] = []
    removed_defs: dict[str, str] = {}
    added_defs: dict[str, str] = {}
    current_file = ""

    for line in diff.raw_diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" b/", 1)
            current_file = parts[1].strip('"') if len(parts) == 2 else ""
            continue
        if line.startswith("+++ ") or line.startswith("--- "):
            continue

        if line.startswith("+"):
            content = line[1:].strip()
            added_lines.append(content)
            if not _is_test_path(current_file):
                for pat in (_PY_DEF_RE, _JS_DEF_RE):
                    m = pat.match(content)
                    if m and not m.group(1).startswith("_"):
                        added_defs[m.group(1)] = m.group(2).strip()
                cm = _PY_CLASS_RE.match(content)
                if cm and not cm.group(1).startswith("_"):
                    added_defs[cm.group(1)] = "<class>"
        elif line.startswith("-"):
            content = line[1:].strip()
            if not _is_test_path(current_file):
                for pat in (_PY_DEF_RE, _JS_DEF_RE):
                    m = pat.match(content)
                    if m and not m.group(1).startswith("_"):
                        removed_defs[m.group(1)] = m.group(2).strip()
                cm = _PY_CLASS_RE.match(content)
                if cm and not cm.group(1).startswith("_"):
                    removed_defs[cm.group(1)] = "<class>"

    # 1. Explicit BREAKING CHANGE marker in added lines/comments/docs
    for line in added_lines:
        if "BREAKING CHANGE:" in line or "BREAKING-CHANGE:" in line:
            detail = line.split(":", 1)[1].strip() or "Contains an explicit breaking change."
            return True, detail

    # 2. Deleted non-test source module
    for file_change in diff.files:
        if file_change.status == "deleted" and _is_code_path(file_change.path):
            return True, f"Removed public module `{file_change.path}`."

    # 3. Removed or incompatible signature change on public functions/classes
    for sym, old_sig in removed_defs.items():
        if sym not in added_defs:
            return True, f"Removed public symbol `{sym}`."
        new_sig = added_defs[sym]
        if old_sig != "<class>" and new_sig != "<class>" and old_sig != new_sig:
            # Adding an optional parameter with `=` is backwards-compatible; changing required args is breaking
            old_params = [p.strip() for p in old_sig.split(",") if p.strip()]
            new_params = [p.strip() for p in new_sig.split(",") if p.strip()]
            old_req = [p for p in old_params if "=" not in p and not p.startswith("*")]
            new_req = [p for p in new_params if "=" not in p and not p.startswith("*")]
            if old_req != new_req:
                return True, f"Changed signature of `{sym}({old_sig})` to `{sym}({new_sig})`."

    return False, None


def _classify_commit_type(diff: DiffSummary) -> str:
    """Heuristically classify a diff into a Conventional Commit type."""
    paths = diff.file_paths
    if not paths:
        return "chore"

    if all(_is_doc_path(p) for p in paths):
        return "docs"
    if all(_is_test_path(p) for p in paths):
        return "test"
    if all(_is_ci_path(p) for p in paths):
        return "ci"
    if all(_is_build_path(p) for p in paths):
        return "build"
    if all(_is_chore_path(p) for p in paths):
        return "chore"

    non_test_files = [f for f in diff.files if not _is_test_path(f.path)]
    target_files = non_test_files or list(diff.files)

    # Check if new source files or new public symbols were introduced
    has_added_code = any(f.status == "added" and _is_code_path(f.path) for f in target_files)
    if has_added_code:
        return "feat"

    diff_lower = diff.raw_diff.lower()
    added_text = "\n".join(
        line[1:].lower()
        for line in diff.raw_diff.splitlines()
        if line.startswith("+") and not line.startswith("+++ ")
    )
    added_symbols = [
        line[1:].strip()
        for line in diff.raw_diff.splitlines()
        if line.startswith("+")
        and not line.startswith("+++ ")
        and any(
            kw in line for kw in ("def ", "async def ", "class ", "function ", "export function ")
        )
    ]
    removed_symbols = [
        line[1:].strip()
        for line in diff.raw_diff.splitlines()
        if line.startswith("-")
        and not line.startswith("--- ")
        and any(
            kw in line for kw in ("def ", "async def ", "class ", "function ", "export function ")
        )
    ]

    if added_symbols and not removed_symbols and diff.total_added >= diff.total_deleted:
        return "feat"

    fix_hits = sum(1 for kw in _FIX_KEYWORDS if kw in added_text)
    refactor_hits = sum(1 for kw in _REFACTOR_KEYWORDS if kw in diff_lower)

    if fix_hits >= 1 and not added_symbols:
        return "fix"
    if any(f.status == "renamed" for f in target_files) or refactor_hits >= 1:
        return "refactor"
    if diff.total_added > max(diff.total_deleted * 2, 5) and added_symbols:
        return "feat"
    if diff.total_deleted > 0 and abs(diff.total_added - diff.total_deleted) <= max(
        3, diff.total_added // 2
    ):
        return "refactor"
    if diff.total_added > 0 and diff.total_deleted == 0:
        return "feat"
    return "chore"


def _build_subject(commit_type: str, diff: DiffSummary, breaking: bool) -> str:
    """Construct a crisp, imperative Conventional Commit subject (<= 72 chars)."""
    files = diff.files
    if not files:
        return "update repository files"

    primary_file = Path(files[0].path).stem
    verb_map = {
        "feat": "add",
        "fix": "fix",
        "docs": "update",
        "test": "add tests for",
        "refactor": "refactor",
        "build": "update build configuration for",
        "ci": "update CI workflow for",
        "chore": "update",
    }
    verb = verb_map.get(commit_type, "update")

    if commit_type == "docs" and len(files) == 1:
        subject = f"update {Path(files[0].path).name.lower()} documentation"
    elif commit_type == "test":
        target = primary_file.removeprefix("test_")
        subject = (
            f"add unit tests for {target}"
            if len(files) == 1
            else f"add unit tests across {len(files)} modules"
        )
    elif len(files) == 1:
        f = files[0]
        if f.status == "added":
            subject = f"{'add' if commit_type != 'fix' else 'fix'} {primary_file} implementation"
        elif f.status == "deleted":
            subject = f"remove {Path(f.path).name}"
        elif f.symbols:
            sym_name = f.symbols[0].split()[-1]
            if commit_type == "feat":
                subject = f"add {sym_name} in {primary_file}"
            elif commit_type == "fix":
                subject = f"fix {sym_name} handling in {primary_file}"
            elif commit_type == "refactor":
                subject = f"refactor {sym_name} in {primary_file}"
            else:
                subject = f"{verb} {sym_name} in {primary_file}"
        else:
            subject = f"{verb} {primary_file}"
    else:
        scope_label = diff.primary_scope or "modules"
        if breaking:
            subject = f"update {scope_label} API across {len(files)} files"
        else:
            subject = f"{verb} {scope_label} across {len(files)} files"

    subject = " ".join(subject.split()).rstrip(".")
    if len(subject) > 72:
        subject = subject[:69].rstrip() + "..."
    return subject


def _build_body(diff: DiffSummary) -> tuple[str, ...]:
    """Generate concise bullet points summarizing changed files and symbols."""
    bullets: list[str] = []
    for file_change in diff.files[:5]:
        bullets.append(_format_file_bullet(file_change))
    remaining = len(diff.files) - 5
    if remaining > 0:
        bullets.append(f"Plus {remaining} additional file(s) changed.")
    return tuple(bullets)


def _format_file_bullet(file_change: FileChange) -> str:
    verb = {
        "added": "Added",
        "deleted": "Removed",
        "renamed": "Renamed",
        "modified": "Updated",
    }.get(file_change.status, "Updated")
    stat = f"+{file_change.added}/-{file_change.deleted}"
    if file_change.symbols:
        syms = ", ".join(file_change.symbols[:3])
        return f"{verb} `{file_change.path}` ({stat}): {syms}"
    return f"{verb} `{file_change.path}` ({stat})"


def generate_commit_heuristic(diff: DiffSummary) -> CommitSuggestion:
    """Deterministically generate a Conventional Commit suggestion from a DiffSummary."""
    if diff.is_empty:
        raise ValueError("Cannot generate a commit suggestion from an empty diff.")

    breaking, breaking_desc = _detect_breaking_change(diff)
    commit_type = _classify_commit_type(diff)
    scope = diff.primary_scope
    subject = _build_subject(commit_type, diff, breaking)
    body = _build_body(diff)

    return CommitSuggestion(
        commit_type=commit_type,
        scope=scope,
        subject=subject,
        body=body,
        breaking_change=breaking,
        breaking_description=breaking_desc,
        provider="heuristic",
    )


def _build_commit_prompts(diff: DiffSummary) -> tuple[str, str]:
    system_prompt = (
        "You are an expert software engineer writing Conventional Commits.\n"
        "Analyze the git diff summary and output ONLY a valid JSON object with keys:\n"
        '  "type": one of ["feat","fix","docs","test","refactor","build","ci","chore"],\n'
        '  "scope": short lowercase string or null,\n'
        '  "subject": imperative lowercase summary <= 72 chars without trailing period,\n'
        '  "body": array of 1-4 short bullet strings (no leading "- "),\n'
        '  "breaking_change": boolean,\n'
        '  "breaking_description": string or null.\n'
    )
    files_summary = "\n".join(
        f"- {f.path} [{f.status}] (+{f.added}/-{f.deleted}) symbols={list(f.symbols)}"
        for f in diff.files
    )
    truncated_diff = diff.raw_diff[:12000]
    user_prompt = (
        f"Source: {diff.source_label}\n"
        f"Detected scopes: {list(diff.scopes)}\n"
        f"Total lines: +{diff.total_added}/-{diff.total_deleted}\n"
        f"Changed files:\n{files_summary}\n\n"
        f"Unified diff:\n{truncated_diff}"
    )
    return system_prompt, user_prompt


def generate_commit_suggestion(
    diff: DiffSummary,
    config: AppConfig | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    fallback_on_error: bool | None = None,
) -> CommitSuggestion:
    """Generate a Conventional Commit suggestion using the configured provider or heuristic."""
    if diff.is_empty:
        raise ValueError("Cannot generate a commit suggestion from an empty diff.")

    cfg = config or AppConfig.from_env()
    resolved = cfg.resolve_provider()
    if resolved == "heuristic":
        return generate_commit_heuristic(diff)

    should_fallback = cfg.llm_provider == "auto" if fallback_on_error is None else fallback_on_error

    system_prompt, user_prompt = _build_commit_prompts(diff)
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
            return generate_commit_heuristic(diff)
        raise

    raw_type = str(data.get("type", "")).strip().lower()
    commit_type = raw_type if raw_type in ALLOWED_TYPES else _classify_commit_type(diff)

    raw_scope = data.get("scope")
    scope = str(raw_scope).strip() if isinstance(raw_scope, str) and raw_scope.strip() else None

    raw_subject = str(data.get("subject", "")).strip().rstrip(".")
    if not raw_subject:
        raw_subject = _build_subject(commit_type, diff, bool(data.get("breaking_change")))
    if len(raw_subject) > 72:
        raw_subject = raw_subject[:69].rstrip() + "..."

    raw_body = data.get("body")
    body_items: list[str] = []
    if isinstance(raw_body, list):
        for item in raw_body:
            text = str(item).strip().lstrip("- ").strip()
            if text:
                body_items.append(text)
    elif isinstance(raw_body, str) and raw_body.strip():
        for line in raw_body.splitlines():
            text = line.strip().lstrip("- ").strip()
            if text:
                body_items.append(text)

    breaking = bool(data.get("breaking_change", False))
    raw_breaking_desc = data.get("breaking_description")
    breaking_desc = (
        str(raw_breaking_desc).strip()
        if breaking and isinstance(raw_breaking_desc, str) and raw_breaking_desc.strip()
        else None
    )

    return CommitSuggestion(
        commit_type=commit_type,
        scope=scope,
        subject=raw_subject,
        body=tuple(body_items),
        breaking_change=breaking,
        breaking_description=breaking_desc,
        provider=resolved,
    )
