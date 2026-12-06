"""Typer + Rich CLI for Conventional Commits, Keep a Changelog, and diff inspection."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from git_changelog_gen import __version__
from git_changelog_gen.config import AppConfig
from git_changelog_gen.services.changelog_gen import (
    generate_changelog,
    generate_changelog_from_diff,
    prepend_changelog,
)
from git_changelog_gen.services.commit_gen import generate_commit_suggestion
from git_changelog_gen.services.git_reader import (
    GitCommandError,
    apply_commit,
    get_diff_summary,
    get_latest_tag,
    read_commit_log,
)
from git_changelog_gen.services.llm_client import LLMProviderError

app = typer.Typer(
    name="git-gen",
    help="Generate Conventional Commits and Keep a Changelog release notes from Git history.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

console = Console()
err_console = Console(stderr=True)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"git-gen {__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show package version and exit.",
        ),
    ] = False,
) -> None:
    """git-commit-changelog-gen CLI."""
    _ = version


@app.command("inspect-diff")
def inspect_diff_command(
    staged: Annotated[
        bool,
        typer.Option(
            "--staged/--all",
            help="Inspect staged changes (--staged) or all working-tree changes (--all).",
        ),
    ] = True,
    from_ref: Annotated[
        str | None,
        typer.Option("--from-ref", help="Optional starting Git ref for a diff range."),
    ] = None,
    to_ref: Annotated[
        str,
        typer.Option("--to-ref", help="Ending Git ref when --from-ref is set."),
    ] = "HEAD",
    repo: Annotated[
        Path | None,
        typer.Option("--repo", help="Path to the target Git repository (defaults to cwd)."),
    ] = None,
) -> None:
    """Inspect changed files, +/- line stats, scopes, and extracted symbol hints."""
    try:
        summary = get_diff_summary(
            staged=staged,
            from_ref=from_ref,
            to_ref=to_ref if from_ref else None,
            repo_path=repo,
        )
    except GitCommandError as exc:
        err_console.print(f"[red]Git error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if summary.is_empty:
        console.print(
            Panel(
                f"No changes detected for [bold]{summary.source_label}[/bold].",
                title="Diff Inspection",
                border_style="yellow",
            )
        )
        raise typer.Exit(code=0)

    table = Table(title=f"Diff Summary ({summary.source_label})", show_lines=False)
    table.add_column("File", style="cyan", no_wrap=False)
    table.add_column("Status", style="magenta")
    table.add_column("+Added", justify="right", style="green")
    table.add_column("-Deleted", justify="right", style="red")
    table.add_column("Symbol Hints", style="white")

    for file_change in summary.files:
        symbols_str = ", ".join(file_change.symbols[:4]) if file_change.symbols else "-"
        table.add_row(
            file_change.path,
            file_change.status,
            f"+{file_change.added}",
            f"-{file_change.deleted}",
            symbols_str,
        )

    console.print(table)
    scopes_display = ", ".join(summary.scopes) if summary.scopes else "none"
    console.print(
        Panel(
            f"[bold]Total:[/bold] {len(summary.files)} file(s), "
            f"[green]+{summary.total_added}[/green] / [red]-{summary.total_deleted}[/red]\n"
            f"[bold]Detected scopes:[/bold] {scopes_display}",
            border_style="blue",
        )
    )


@app.command("commit")
def commit_command(
    staged: Annotated[
        bool,
        typer.Option(
            "--staged/--all",
            help="Analyze staged changes (--staged) or all working-tree changes (--all).",
        ),
    ] = True,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply", help="Create the Git commit immediately with the generated message."
        ),
    ] = False,
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Override LLM_PROVIDER (auto|ollama|gemini|openai|heuristic).",
        ),
    ] = None,
    repo: Annotated[
        Path | None,
        typer.Option("--repo", help="Path to the target Git repository (defaults to cwd)."),
    ] = None,
) -> None:
    """Generate a Conventional Commit message from staged or working-tree changes."""
    try:
        config = AppConfig.from_env(provider_override=provider)
        diff = get_diff_summary(staged=staged, repo_path=repo)
    except (ValueError, GitCommandError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if diff.is_empty:
        hint = (
            "Stage files with `git add` or re-run with `--all`."
            if staged
            else "Working tree is clean."
        )
        console.print(
            Panel(
                f"No changes found ({diff.source_label}). {hint}",
                title="Nothing to Commit",
                border_style="yellow",
            )
        )
        raise typer.Exit(code=1)

    try:
        suggestion = generate_commit_suggestion(diff, config=config)
    except LLMProviderError as exc:
        err_console.print(f"[red]LLM provider error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    message = suggestion.format_message()
    console.print(
        Panel(
            message,
            title=f"Suggested Commit ({suggestion.provider})",
            subtitle=f"+{diff.total_added}/-{diff.total_deleted} across {len(diff.files)} file(s)",
            border_style="green",
        )
    )

    if apply:
        try:
            output = apply_commit(message, stage_all=not staged, repo_path=repo)
        except GitCommandError as exc:
            err_console.print(f"[red]Commit failed:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        console.print(f"[bold green]Committed:[/bold green] {output}")


@app.command("changelog")
def changelog_command(
    from_ref: Annotated[
        str | None,
        typer.Option("--from-ref", help="Start ref/tag (defaults to latest tag if present)."),
    ] = None,
    to_ref: Annotated[
        str,
        typer.Option("--to-ref", help="End ref/tag or commit."),
    ] = "HEAD",
    version: Annotated[
        str,
        typer.Option("--version", "-v", help="Release version heading (e.g. 0.2.0 or Unreleased)."),
    ] = "0.2.0",
    write: Annotated[
        bool,
        typer.Option("--write", help="Prepend the generated release notes to CHANGELOG.md."),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Target changelog file path when --write is used."),
    ] = None,
    use_diff: Annotated[
        bool,
        typer.Option(
            "--diff",
            help="Generate release notes from diff between --from-ref and --to-ref instead of commit log.",
        ),
    ] = False,
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Override LLM_PROVIDER (auto|ollama|gemini|openai|heuristic).",
        ),
    ] = None,
    repo: Annotated[
        Path | None,
        typer.Option("--repo", help="Path to the target Git repository (defaults to cwd)."),
    ] = None,
) -> None:
    """Generate Keep a Changelog Markdown release notes for a commit or diff range."""
    try:
        config = AppConfig.from_env(provider_override=provider)
        effective_from = from_ref if from_ref is not None else get_latest_tag(repo)
        if use_diff:
            if effective_from is None:
                err_console.print(
                    "[red]Error:[/red] --diff requires --from-ref when no Git tags exist."
                )
                raise typer.Exit(code=1)
            diff = get_diff_summary(
                staged=False,
                from_ref=effective_from,
                to_ref=to_ref,
                repo_path=repo,
            )
            release = generate_changelog_from_diff(
                diff,
                version=version,
                from_ref=effective_from,
                to_ref=to_ref,
            )
        else:
            commits = read_commit_log(
                from_ref=effective_from,
                to_ref=to_ref,
                repo_path=repo,
            )
            if not commits:
                scope_msg = f"{effective_from}..{to_ref}" if effective_from else to_ref
                console.print(
                    Panel(
                        f"No commits found in range [bold]{scope_msg}[/bold].",
                        title="Empty Release Range",
                        border_style="yellow",
                    )
                )
                raise typer.Exit(code=1)
            release = generate_changelog(
                commits,
                version=version,
                from_ref=effective_from,
                to_ref=to_ref,
                config=config,
            )
    except (ValueError, GitCommandError, LLMProviderError) as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    markdown_output = release.to_markdown()
    console.print(
        Panel(Markdown(markdown_output), title=f"Changelog [{version}]", border_style="cyan")
    )

    if write:
        base_dir = repo if repo is not None else Path.cwd()
        target_path = output if output is not None else (base_dir / "CHANGELOG.md")
        prepend_changelog(target_path, release)
        console.print(f"[bold green]Updated:[/bold green] {target_path}")
