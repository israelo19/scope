"""Terminal output. Everything goes to stderr except the diff and the dry-run list."""

import re
import sys
import termios
import threading
import time
from contextlib import contextmanager

from .context import Loaded
from .llm import Usage
from .repomap import estimate_tokens
from .selector import Pick

GREEN, RED, CYAN, DIM, RESET = "\033[32m", "\033[31m", "\033[36m", "\033[2m", "\033[0m"


# Control characters and text-direction overrides, which could hide or rewrite what the user
# is asked to approve. File names, file contents and model output are all untrusted.
_CONTROL = re.compile(r"\r(?!\n)|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    return _CONTROL.sub("\ufffd", text)


def say(message: str) -> None:
    print(clean(message), file=sys.stderr, flush=True)


def show_files(picks: list[Pick], loaded: list[Loaded], dropped: list[str], to) -> None:
    by_path = {item.file.path: item for item in loaded}
    width = max((len(p.path) for p in picks), default=0)
    print("selected files:", file=to)
    for p in picks:
        if item := by_path.get(p.path):
            size = f"~{estimate_tokens(item.text):,} tok" + (" (excerpt)" if item.partial else "")
            print(clean(f"  {p.role:7} {p.path:{width}}  {size}  {p.reason}"), file=to)
    if dropped:
        print(f"  over budget, left out: {', '.join(dropped)} (raise --budget)", file=to)


def show_usage(usage: Usage) -> None:
    for c in usage.calls:
        cost = f"${c.cost:.4f}" if c.cost is not None else "cost unknown"
        say(f"  {c.step:9} {c.model}  {c.input_tokens:,} in  {c.output_tokens:,} out  {cost}")
    total = usage.cost
    say(f"  total     {f'~${total:.4f}' if total is not None else 'cost unknown'}")
    if usage.unfinished:
        say("  A call that was cut short may also be billed. It is not in this total.")


def confirm(question: str) -> bool:
    """Ask on stderr. Anything but an explicit yes means no."""
    # With `scope "..." > fix.patch` the diff was never on screen, so there is nothing to approve.
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        say(
            "Not asking to apply, because the diff was not shown in a terminal. Use --yes to apply."
        )
        return False
    # Drop keys pressed while the model was working, so they cannot approve an unread diff.
    termios.tcflush(sys.stdin, termios.TCIFLUSH)
    print(question, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def paint_diff(diff: str) -> str:
    if not sys.stdout.isatty():
        return diff
    out = []
    for line in re.findall(r"[^\n]*\n", clean(diff)):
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
