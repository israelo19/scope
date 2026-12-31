"""Terminal output. Everything goes to stderr except the diff and the dry-run list."""

import sys
import threading
import time
from contextlib import contextmanager

from .context import Loaded
from .llm import Usage
from .repomap import estimate_tokens
from .selector import Pick

GREEN, RED, CYAN, DIM, RESET = "\033[32m", "\033[31m", "\033[36m", "\033[2m", "\033[0m"


def say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def show_files(picks: list[Pick], loaded: list[Loaded], dropped: list[str], to) -> None:
    by_path = {item.file.path: item for item in loaded}
    width = max((len(p.path) for p in picks), default=0)
    print("selected files:", file=to)
    for p in picks:
        if item := by_path.get(p.path):
            size = f"~{estimate_tokens(item.text):,} tok" + (" (excerpt)" if item.partial else "")
            print(f"  {p.role:7} {p.path:{width}}  {size}  {p.reason}", file=to)
    if dropped:
        print(f"  over budget, left out: {', '.join(dropped)} (raise --budget)", file=to)


def show_usage(usage: Usage) -> None:
    for c in usage.calls:
        cost = f"${c.cost:.4f}" if c.cost is not None else "cost unknown"
        say(f"  {c.step:9} {c.model}  {c.input_tokens:,} in  {c.output_tokens:,} out  {cost}")
    total = usage.cost
    say(f"  total     {f'~${total:.4f}' if total is not None else 'cost unknown'}")


def confirm(question: str) -> bool:
    """Ask on stderr. Anything but an explicit yes, including no terminal, means no."""
    if not sys.stdin.isatty():
        say("No terminal to confirm in. Re-run with --yes to apply.")
        return False
    print(question, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def paint_diff(diff: str) -> str:
    if not sys.stdout.isatty():
        return diff
    out = []
    # Escape codes inside a file could hide lines from the person reviewing the diff.
    for line in diff.replace("\x1b", "␛").splitlines(keepends=True):
        colour = {"+": GREEN, "-": RED, "@": CYAN}.get(line[0], "")
        if line.startswith(("+++", "---", "diff ")):
            colour = DIM
        out.append(f"{colour}{line.rstrip()}{RESET}\n" if colour else line)
    return "".join(out)


class _Progress:
    chars = 0

    def received(self, text: str) -> None:
        self.chars += len(text)


@contextmanager
def status(label: str):
    """A live elapsed-time line. The worker can think for a minute before any text arrives."""
    progress = _Progress()
    if not sys.stderr.isatty():
        say(f"{label}...")
        yield progress
        return
    done, start = threading.Event(), time.monotonic()

    def tick() -> None:
        while not done.wait(0.2):
            wrote = f", {progress.chars:,} chars written" if progress.chars else ""
            line = f"{label}... {time.monotonic() - start:.0f}s{wrote}"
            print(f"\r\033[K{DIM}{line}{RESET}", end="", file=sys.stderr, flush=True)

    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    try:
        yield progress
    finally:
        done.set()
        ticker.join()
        print("\r\033[K", end="", file=sys.stderr, flush=True)
