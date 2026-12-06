# git-commit-changelog-gen

A fast, zero-bloat CLI and Python library that turns Git diffs and commit history into **Conventional Commits** and **Keep a Changelog** Markdown release notes — using local **Ollama**, **Gemini**, **OpenAI-compatible** APIs, or a deterministic AST/diff **heuristic** fallback (works offline with zero API keys).

## Features

- **Pure Unified-Diff & Git Log Inspection**: Safely wraps `git` via `subprocess.run(..., shell=False)` to extract changed files, `--numstat` counts, repository scopes, and Python/JavaScript/TypeScript symbol hints (`def`, `async def`, `class`, `function`).
- **Conventional Commits Generator (`git-gen commit`)**: Produces `type(scope): subject` headers, structured bullet bodies, and automatic breaking-change detection (`!` + `BREAKING CHANGE:` footer).
- **Keep a Changelog Generator (`git-gen changelog`)**: Groups commit logs or diff ranges into `Breaking Changes`, `Added / Features`, `Fixed`, `Documentation`, `Refactors & Chore`, and `Tests`, with idempotent prepending to `CHANGELOG.md`.
- **Flexible Provider Routing**: Configure `auto`, `ollama`, `gemini`, `openai`, or `heuristic` via `.env` or `--provider`.
- **Rich Terminal Output**: Clean tables, syntax-highlighted Markdown panels, and optional `--apply` / `--write` automation flags.

## Architecture

```
src/git_changelog_gen/
├── __init__.py
├── __main__.py              # `python -m git_changelog_gen`
├── cli.py                   # Typer + Rich CLI (`commit`, `changelog`, `inspect-diff`)
├── config.py                # Typed `AppConfig` loaded from environment / .env
├── models.py                # `FileChange`, `DiffSummary`, `CommitSuggestion`, `ChangelogRelease`
└── services/
    ├── git_reader.py        # Safe git subprocess wrapper & unified-diff parser
    ├── llm_client.py        # Unified httpx client for Ollama, Gemini, and OpenAI-compatible APIs
    ├── commit_gen.py        # LLM + deterministic diff heuristic Conventional Commit generator
    └── changelog_gen.py     # Keep a Changelog grouper & idempotent CHANGELOG.md writer
```

## Installation

### With `uv` (recommended)

```bash
uv sync --python 3.12
uv run git-gen --help
```

### With `pip`

```bash
pip install -e .
git-gen --help
```

You can also invoke it as a module:

```bash
python -m git_changelog_gen --help
```

## Quickstart

### 1. Inspect staged or working-tree changes

```bash
git-gen inspect-diff --staged
git-gen inspect-diff --all
```

### 2. Generate (and optionally apply) a Conventional Commit

```bash
# Preview suggestion for staged changes
git-gen commit --staged

# Include unstaged changes and apply directly
git-gen commit --all --apply

# Force offline deterministic heuristic mode
git-gen commit --staged --provider heuristic
```

### 3. Generate & prepend release notes to `CHANGELOG.md`

```bash
# Preview release notes since the latest tag
git-gen changelog --version 0.2.0

# Generate for a specific commit range and prepend to CHANGELOG.md
git-gen changelog --from-ref v0.1.0 --to-ref HEAD --version 0.2.0 --write
```

## Configuration

Copy `.env.example` to `.env` and configure whichever provider you prefer:

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto`, `ollama`, `gemini`, `openai`, or `heuristic` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local or remote Ollama server URL |
| `OLLAMA_MODEL` | `llama3.2` | Ollama model name |
| `GEMINI_API_KEY` | — | Google Gemini API key |
| `GEMINI_MODEL` | `gemini-2.0-flash` | Gemini model ID |
| `OPENAI_API_KEY` | — | OpenAI or OpenAI-compatible API key |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible base URL |
| `OPENAI_MODEL` | `gpt-4o-mini` | Chat completion model name |
| `REQUEST_TIMEOUT` | `30.0` | HTTP request timeout in seconds |

In `auto` mode, the provider resolves in order: `gemini` (if `GEMINI_API_KEY` is set) → `openai` (if `OPENAI_API_KEY` is set) → `ollama` (if `OLLAMA_MODEL` or `OLLAMA_BASE_URL` is configured) → `heuristic`. If an LLM call fails in `auto` mode, it gracefully falls back to `heuristic`.

## Development & Testing

```bash
uv sync --python 3.12
uv run ruff format --check .
uv run ruff check .
uv run pytest -v
```

## License

MIT License — see [LICENSE](LICENSE).
