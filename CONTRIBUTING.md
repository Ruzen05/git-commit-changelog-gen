# Contributing to git-commit-changelog-gen

Thank you for your interest in contributing!

## Development Setup

1. Ensure Python 3.11+ and [`uv`](https://docs.astral.sh/uv/) are installed.
2. Clone the repository and sync dependencies:
   ```bash
   uv sync --python 3.12
   ```
3. Verify formatting, linting, and tests pass before making changes:
   ```bash
   uv run ruff format --check .
   uv run ruff check .
   uv run pytest -v
   ```

## Coding Standards

- Follow [Conventional Commits](https://www.conventionalcommits.org/) for commit messages (or run `uv run git-gen commit`!).
- Never use `shell=True` in subprocess calls.
- Keep all code typed and formatted with `ruff`.
- Add unit or integration tests in `tests/` for every new feature or bug fix.
