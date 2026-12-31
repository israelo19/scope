"""The `scope` command: select files, get a change, show it, apply it on confirmation."""

import argparse
import sys
from pathlib import Path

from . import __version__
from .config import Config, load_config
from .context import Loaded, pack
from .llm import Claude, ScopeError
from .patch import EditError, unified_diff, write_changes
from .prefilter import extract_terms, rank
from .repomap import RepoMap, build_map, find_root, read_source
from .selector import Pick, select
from .ui import confirm, paint_diff, say, show_files, show_usage, status
from .worker import solve


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scope",
        usage='%(prog)s "TASK" [options]',
        description="Point a strong coding model at one task, scoped to only the files it needs.",
        epilog='example: scope "fix the docker healthcheck"',
    )
    p.add_argument("task", help="what to do, in plain words; put it before --files")
    p.add_argument("--model", help="worker model that writes the change")
    p.add_argument("--selector-model", help="cheap model that picks the files")
    p.add_argument("--budget", type=int, metavar="TOKENS", help="most file content to send")
    p.add_argument("--files", nargs="+", metavar="FILE", help="use these files, skip selection")
    p.add_argument("--dry-run", action="store_true", help="show the selected files and stop")
    p.add_argument("--yes", action="store_true", help="apply the change without asking")
    p.add_argument("--version", action="version", version=f"scope {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    claude = None
    try:
        root = find_root(Path.cwd())
        if root in (Path.home().resolve(), Path("/")):
            raise ScopeError("Run scope inside a project folder, not your home or root folder.")
        config = load_config(root)
        for name in ("model", "selector_model", "budget"):
            if (value := getattr(args, name)) is not None:
                setattr(config, name, value)
        if not args.task.strip() or config.budget <= 0:
            raise ScopeError("Give a task in words, and a budget above zero.")
        claude = Claude()
        return run(args, config, root, claude)
    except (ScopeError, EditError, OSError) as e:
        say(f"scope: {e}")
        return 1
    except KeyboardInterrupt:
        say("\nStopped.")
        return 130
    finally:
        # Tokens already spent are reported even when a later step fails.
        if claude and (claude.usage.calls or claude.usage.unfinished):
            show_usage(claude.usage)


def run(args: argparse.Namespace, config: Config, root: Path, claude: Claude) -> int:
    with status("mapping the repo"):
        repo = build_map(root, config.exclude)
    if args.files:
        picks, runners_up = manual_picks(args.files, repo), []
    else:
        picks, runners_up = auto_picks(args.task, config, repo, claude)

    loaded, dropped = pack(
        [repo.files[p.path] for p in picks], extract_terms(args.task), config.budget
    )
    show_files(picks, loaded, dropped, to=sys.stdout if args.dry_run else sys.stderr)
    if args.dry_run:
        return 0
    return apply_change(args, config, repo, claude, loaded, dropped + runners_up)


def auto_picks(
    task: str, config: Config, repo: RepoMap, claude: Claude
) -> tuple[list[Pick], list[str]]:
    """The chosen files, and the paths of the ones that came close."""
    if not repo.files:
        raise ScopeError(f"No readable text files in {repo.root}.")
    if left_out := ", ".join(f"{n:,} {reason}" for reason, n in repo.skipped.items() if n):
        say(f"files left out of the map: {left_out}")
    matches = rank(repo.files, task)
    if not matches:
        say("no file shares a word with the task, so choosing from the repo map alone")
    with status(f"{config.selector_model} is choosing from {len(repo.files)} files"):
        picks, runners_up, unknown = select(claude, config.selector_model, task, repo, matches)
    if unknown:
        say(f"ignored paths that are not in the map: {', '.join(unknown)}")
    if not picks:
        raise ScopeError("No relevant files found. Reword the task, or name files with --files.")
    return picks, runners_up


def manual_picks(names: list[str], repo: RepoMap) -> list[Pick]:
    """Files the user named. Ignore and sensitivity rules do not apply to an explicit choice."""
    picks = []
    for name in dict.fromkeys(names):
        # Accept paths relative to where the user is standing, or to the repo root.
        found = next((p for p in (Path.cwd() / name, repo.root / name) if p.is_file()), None)
        full = found.resolve() if found else None
        if not full or not full.is_relative_to(repo.root):
            raise ScopeError(f"No such file in this repo: {name}")
        path = full.relative_to(repo.root).as_posix()
        file = repo.files.get(path) or read_source(repo.root, path)
        if not file:
            raise ScopeError(f"Not a readable text file: {name}")
        repo.files[path] = file
        picks.append(Pick(path, "edit", "named with --files"))
    return picks


def apply_change(
    args: argparse.Namespace,
    config: Config,
    repo: RepoMap,
    claude: Claude,
    loaded: list[Loaded],
    left_out: list[str],
) -> int:
    with status(f"{config.model} is working") as progress:
        result = solve(
            claude,
            config.model,
            args.task,
            repo,
            loaded,
            left_out,
            config.budget,
            progress.received,
        )
    if result.added:
        say(f"the worker also asked for: {', '.join(result.added)}")
    say(f"\n{result.explanation}\n")
    if not result.changes:
        say("No changes proposed.")
        return 0
    # Only the diff goes to stdout, so `scope "..." > fix.patch` just works.
    sys.stdout.write(paint_diff(unified_diff(result.changes)))
    sys.stdout.flush()
    if not (args.yes or confirm("apply? [y/N] ")):
        say("Not applied.")
        return 0
    write_changes(result.changes, repo.root)
    say(f"Applied to {len(result.changes)} file(s).")
    return 0
