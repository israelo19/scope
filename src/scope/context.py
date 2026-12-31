"""Fit file contents into a token budget."""

from collections.abc import Iterable
from dataclasses import dataclass

from .prefilter import count_hits
from .repomap import CHARS_PER_TOKEN, SourceFile, estimate_tokens

BLOCK = 40  # lines per block when a file has to be cut down


@dataclass
class Loaded:
    file: SourceFile
    text: str  # what the model sees: the whole file, or an excerpt
    partial: bool = False


def excerpt(text: str, terms: Iterable[str], max_tokens: int) -> str:
    """Keep the blocks of a long file that best match the task, in their original order."""
    lines = text.splitlines(keepends=True)
    blocks = ["".join(lines[i : i + BLOCK]) for i in range(0, len(lines), BLOCK)]

    def score(i: int) -> tuple:
        lowered = blocks[i].lower()
        hits = [count_hits(t, blocks[i], lowered) for t in terms]
        # Distinct terms first, then volume; the opening block wins ties for its imports.
        return -sum(h > 0 for h in hits), -sum(hits), i

    keep, used = set(), 0
    best_first = sorted(range(len(blocks)), key=score)
    for i in best_first:
        cost = estimate_tokens(blocks[i])
        if used + cost <= max_tokens:
            keep.add(i)
            used += cost
    if not keep:  # very long lines: show the start of the best block rather than nothing
        start = blocks[best_first[0]][: int(max_tokens * CHARS_PER_TOKEN)]
        return f"{start}\n[... the rest is omitted ...]\n"

    out, gap = [], None
    for i, block in enumerate([*blocks, ""]):
        if i in keep or i == len(blocks):
            if gap is not None:
                last = min(i * BLOCK, len(lines))
                out.append(f"[... lines {gap * BLOCK + 1}-{last} omitted ...]\n")
                gap = None
            out.append(block)
        elif gap is None:
            gap = i
    return "".join(out)


def fair_share(files: list[SourceFile], budget: int, most: int) -> int:
    """The largest per-file limit, up to `most`, at which every file still gets some room."""
    left = budget
    for i, size in enumerate(sorted(f.tokens for f in files)):
        share = left // (len(files) - i)
        if size > share:
            return min(share, most)
        left -= size  # a small file leaves its unused share to the bigger ones
    return most


def pack(
    files: list[SourceFile], terms: Iterable[str], budget: int, per_file: int | None = None
) -> tuple[list[Loaded], list[str]]:
    """Load ranked files until the budget runs out. Returns (loaded, dropped paths)."""
    loaded, dropped, left = [], [], budget
    for i, file in enumerate(files):
        limit = min(left, per_file or left)
        if i == 0 and not per_file and file.tokens > left:
            # Cutting the top file a little more is better than losing all the others.
            limit = max(left - sum(f.tokens for f in files[1:]), left // 2)
        if file.tokens <= limit:
            loaded.append(Loaded(file, file.text))
            left -= file.tokens
        elif limit and (per_file or not loaded):
            # Only the top-ranked file is worth cutting down; a lower one is dropped whole.
            text = excerpt(file.text, terms, limit)
            loaded.append(Loaded(file, text, partial=True))
            left -= min(left, estimate_tokens(text))
        else:
            dropped.append(file.path)
    return loaded, dropped


def render(loaded: list[Loaded]) -> str:
    """Files as tagged blocks, which keep code readable and need no escaping."""
    # Pick a tag no file contains, so a file cannot close its own block and pose as the prompt.
    tag = "file"
    while any(f"</{tag}" in item.text for item in loaded):
        tag += "_"
    parts = []
    for item in loaded:
        note = ' note="excerpt: some lines are omitted"' if item.partial else ""
        body = item.text if item.text.endswith("\n") else item.text + "\n"
        parts.append(f'<{tag} path="{item.file.path}"{note}>\n{body}</{tag}>')
    return "\n\n".join(parts)
