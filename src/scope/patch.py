"""Turn the worker's edit blocks into file changes, a real unified diff, and safe writes.

The model never writes diff headers or line numbers, which models get wrong. It quotes the
lines to replace; every block must match the file exactly once, and difflib builds the diff.
"""

import difflib
import heapq
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .repomap import SourceFile, read_source

_OPEN = r'^<(?P<tag>edit|create|delete) path="(?P<path>[^"\n]+)"[ ]*'
_BLOCK = re.compile(_OPEN + r"(?:/>|>\n(?P<body>.*?)^</(?P=tag)>)", re.M | re.S)
_PAIR = re.compile(r"^<search>\n(.*?)^</search>\s*^<replace>\n(.*?)^</replace>[ ]*$", re.M | re.S)


class EditError(Exception):
    """An edit block that cannot be applied. The message is written for the model to act on."""


@dataclass
class Change:
    path: str
    old: str | None  # None when the file is created
    new: str | None  # None when the file is deleted
    crlf: bool = False


def parse_changes(answer: str, visible: dict[str, SourceFile], root: Path) -> list[Change]:
    """Apply every edit block in memory. Raises EditError listing all failures at once."""
    changes: dict[str, Change] = {}
    errors = []
    for block in _BLOCK.finditer(answer):
        try:
            _apply_block(block, changes, visible, root)
        except EditError as e:
            errors.append(str(e))
    # An opening tag that never became a block means malformed or unfinished output.
    if len(re.findall(_OPEN, answer, re.M)) != len(_BLOCK.findall(answer)):
        errors.append("One of the edit blocks is malformed or is missing its closing tag.")
    # A leftover closing tag means a block ended early, inside its own content.
    elif re.search(r"^</(?:edit|create)>", _BLOCK.sub("", answer), re.M):
        errors.append("A block contains a line that starts with its own closing tag.")
    if errors:
        raise EditError("\n\n".join(errors))
    return [c for c in changes.values() if c.old != c.new]


def _apply_block(block: re.Match, changes: dict, visible: dict, root: Path) -> None:
    tag, body = block["tag"], block["body"] or ""
    path = str(PurePosixPath(block["path"]))  # `./a.py` and `a.py` are the same file
    _check_path(path, root)
    if tag == "create":
        if path in visible or path in changes or (root / path).exists():
            raise EditError(f"{path} already exists. Use an <edit> block to change it.")
        changes[path] = Change(path, None, body)
        return
    if path not in visible and path not in changes:
        raise EditError(f"{path} was not provided, so it cannot be changed. Use <need_files>.")
    if path not in changes:
        changes[path] = Change(path, visible[path].text, visible[path].text, visible[path].crlf)
    change = changes[path]
    if tag == "delete":
        change.new = None
        return
    if change.new is None:
        raise EditError(f"{path} is deleted by an earlier block.")
    pairs = _PAIR.findall(body)
    # Anything outside the pairs means tags inside the content; writing that would corrupt a file.
    if not pairs or _PAIR.sub("", body).strip():
        raise EditError(f"The edit for {path} needs one <search> and one <replace> section.")
    for search, replace in pairs:
        change.new = _replace(path, change.new, search, replace)


def _replace(path: str, text: str, search: str, replace: str) -> str:
    """Replace the single place `search` matches: exactly, else ignoring trailing spaces."""
    if not search.strip():
        if not text.strip():
            return replace  # filling in an empty file, such as __init__.py
        raise EditError(f"An edit for {path} has an empty <search>. Quote the lines to replace.")
    lines, wanted = _split(text), _split(search)
    for clean in (lambda s: s.rstrip("\r\n"), str.rstrip):
        have, want = [clean(line) for line in lines], [clean(line) for line in wanted]
        at = [i for i in range(len(have) - len(want) + 1) if have[i : i + len(want)] == want]
        if len(at) > 1:
            where = ", ".join(str(i + 1) for i in at[:5])
            raise EditError(
                f"A <search> for {path} matches {len(at)} places (lines {where}). "
                "Quote more surrounding lines so it matches only one."
            )
        if at:
            end = at[0] + len(want)
            # Keep a missing final newline missing.
            if end == len(lines) and not text.endswith("\n"):
                replace = replace.removesuffix("\n")
            # In a file with mixed endings, follow the lines being replaced.
            if lines[at[0]].endswith("\r\n"):
                replace = re.sub(r"\r?\n", "\r\n", replace)
            return "".join(lines[: at[0]]) + replace + "".join(lines[end:])
    raise EditError(
        f"A <search> for {path} does not match the file. You wrote:\n{search}"
        f"The closest lines in the file are:\n{_closest(lines, wanted)}"
    )


def _closest(lines: list[str], wanted: list[str]) -> str:
    """The most similar stretch of the file, so the model can correct its quote."""
    size = len(wanted)
    matcher = difflib.SequenceMatcher(None, autojunk=False)
    matcher.set_seq2("".join(wanted))

    def similarity(i: int, measure) -> float:
        matcher.set_seq1("".join(lines[i : i + size]))
        return measure()

    starts = range(max(1, len(lines) - size + 1))
    # ratio() takes seconds on a long file, so only run it on the best cheap estimates.
    likely = heapq.nlargest(20, starts, key=lambda i: similarity(i, matcher.quick_ratio))
    best = max(likely, key=lambda i: similarity(i, matcher.ratio))
    return "".join(lines[max(0, best - 2) : best + size + 2])


def _check_path(path: str, root: Path) -> None:
    """Model output is untrusted: stay inside the repo and out of .git."""
    parts = PurePosixPath(path).parts
    inside = (root / path).resolve().is_relative_to(root.resolve())
    if not parts or path.startswith("/") or ".." in parts or not inside:
        raise EditError(f"{path} is outside the repository.")
    if any(part.lower() == ".git" for part in parts):
        raise EditError(f"{path} is inside .git, which must not be changed.")


def unified_diff(changes: list[Change]) -> str:
    """A diff that `git apply` accepts, including new files, deletions and odd endings."""
    out = []
    for c in changes:
        out.append(f"diff --git a/{c.path} b/{c.path}\n")
        if c.old is None:
            out.append("new file mode 100644\n")
        elif c.new is None:
            out.append("deleted file mode 100644\n")
        before, after = _native(c.old, c.crlf), _native(c.new, c.crlf)
        for line in difflib.unified_diff(
            _split(before),
            _split(after),
            "/dev/null" if c.old is None else f"a/{c.path}",
            "/dev/null" if c.new is None else f"b/{c.path}",
        ):
            out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


def write_changes(changes: list[Change], root: Path) -> None:
    """Write everything, or nothing if a file changed since it was read or cannot be written."""
    for c in changes:
        now = read_source(root, c.path, max_bytes=1 << 40)
        # read_source also gives None for a binary file, so check that a new path is really free.
        taken = c.old is None and os.path.lexists(root / c.path)
        if taken or (now.text if now else None) != c.old:
            raise EditError(f"{c.path} changed on disk while the model was working.")

    staged: list[tuple[Change, Path, str]] = []
    try:
        # Write every file beside its target first. This is the step that can fail, for example
        # on a full disk. Deletions get a temporary file too, to prove the folder is writable.
        for c in changes:
            full = root / c.path
            full.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(dir=full.parent, prefix=".scope-")
            staged.append((c, full, temp))
            with os.fdopen(fd, "wb") as f:
                f.write(_native(c.new, c.crlf).encode())
            os.chmod(temp, full.stat().st_mode if c.old is not None else 0o644)
        for c, full, temp in staged:
            if c.new is None:
                full.unlink()
            else:
                os.replace(temp, full)
    except OSError as e:
        raise EditError(f"Could not write the change: {e}") from e
    finally:
        for _, _, temp in staged:
            Path(temp).unlink(missing_ok=True)


def _native(text: str | None, crlf: bool) -> str:
    return (text or "").replace("\n", "\r\n") if crlf else text or ""


def _split(text: str) -> list[str]:
    # Split on \n only: str.splitlines would also break on form feeds and Unicode separators.
    return re.findall(r"[^\n]*\n|[^\n]+", text)
