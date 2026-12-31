"""Turn the worker's edit blocks into file changes, a real unified diff, and safe writes.

The model never writes diff headers or line numbers, which models get wrong. It quotes the
lines to replace; every block must match the file exactly once, and difflib builds the diff.
"""

import difflib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .repomap import SourceFile, read_source

_OPEN = r'^<(?P<tag>edit|create|delete) path="(?P<path>[^"\n]+)"[ ]*'
_BLOCK = re.compile(_OPEN + r"(?:/>|>\n(?P<body>.*?)^</(?P=tag)>)", re.M | re.S)
_SEARCH = re.compile(
    r"\A<search>\n(?P<search>.*?)^</search>\s*^<replace>\n(?P<replace>.*?)^</replace>\s*\Z",
    re.M | re.S,
)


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
    if errors:
        raise EditError("\n\n".join(errors))
    return [c for c in changes.values() if c.old != c.new]


def _apply_block(block: re.Match, changes: dict, visible: dict, root: Path) -> None:
    tag, path, body = block["tag"], block["path"], block["body"] or ""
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
    parts = _SEARCH.match(body)
    if not parts:
        raise EditError(f"The edit for {path} needs one <search> and one <replace> section.")
    change.new = _replace(path, change.new, parts["search"], parts["replace"])


def _replace(path: str, text: str, search: str, replace: str) -> str:
    """Replace the single place `search` matches: exactly, else ignoring trailing spaces."""
    if not search.strip():
        raise EditError(f"An edit for {path} has an empty <search>. Quote the lines to replace.")
    lines, wanted = text.splitlines(keepends=True), search.splitlines()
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
            return "".join(lines[: at[0]]) + replace + "".join(lines[end:])
    raise EditError(
        f"A <search> for {path} does not match the file. You wrote:\n{search}"
        f"The closest lines in the file are:\n{_closest(lines, wanted)}"
    )


def _closest(lines: list[str], wanted: list[str]) -> str:
    """The most similar stretch of the file, so the model can correct its quote."""
    size = len(wanted)
    target = "\n".join(wanted)

    def similarity(i: int) -> float:
        window = "".join(lines[i : i + size])
        matcher = difflib.SequenceMatcher(None, window, target, autojunk=False)
        # Cheap upper bounds first; full comparison of every window is slow on long files.
        return matcher.ratio() if matcher.real_quick_ratio() > 0.5 < matcher.quick_ratio() else 0

    best = max(range(max(1, len(lines) - size + 1)), key=similarity, default=0)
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
    """Write everything, or nothing if any file changed since it was read."""
    for c in changes:
        now = read_source(root, c.path, max_bytes=1 << 40)
        if (now.text if now else None) != c.old:
            raise EditError(f"{c.path} changed on disk while the model was working.")
    for c in changes:
        full = root / c.path
        if c.new is None:
            full.unlink()
            continue
        full.parent.mkdir(parents=True, exist_ok=True)
        # Write beside the target, then swap, so a crash never leaves half a file.
        fd, temp = tempfile.mkstemp(dir=full.parent, prefix=".scope-")
        with os.fdopen(fd, "wb") as f:
            f.write(_native(c.new, c.crlf).encode())
        os.chmod(temp, full.stat().st_mode if c.old is not None else 0o644)
        os.replace(temp, full)


def _native(text: str | None, crlf: bool) -> str:
    return (text or "").replace("\n", "\r\n") if crlf else text or ""


def _split(text: str) -> list[str]:
    # Split on \n only: str.splitlines would also break on form feeds and Unicode separators.
    return re.findall(r"[^\n]*\n|[^\n]+", text)
