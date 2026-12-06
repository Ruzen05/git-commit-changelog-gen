# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-06

### Added / Features
- **git_reader**: Safe `subprocess.run(..., shell=False)` Git wrapper and pure unified-diff parser extracting file stats, directory scopes, and Python/JS symbol hints.
- **commit_gen**: Conventional Commit generator supporting Ollama, Gemini, OpenAI-compatible APIs, and deterministic heuristic classification with breaking-change detection.
- **changelog_gen**: Keep a Changelog release notes generator and idempotent `CHANGELOG.md` prepender.
- **cli**: Typer + Rich CLI (`git-gen commit`, `git-gen changelog`, `git-gen inspect-diff`) and `python -m git_changelog_gen`.
