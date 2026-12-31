"""Cheap per-file summaries for the repo map: signatures for code, keys for config.

Regex rather than tree-sitter on purpose: no native grammars to install or download,
and a selector only needs to know roughly what a file defines.
"""

import re
from pathlib import PurePosixPath

MAX_LINE = 110

# One broad pattern per language family, matched after a line's indentation.
# `(?<!\s)` marks forms that only count at top level, so function locals stay out.
_PY = r"(async def|def|class)\s+\w+|@\w+[\w.]*\.(get|post|put|patch|delete|route|command)\b"
_JS = (
    r"(export\s+)?(default\s+)?(declare\s+)?(abstract\s+)?(async\s+)?"
    r"(function\*?|class|interface|type|enum|namespace)\s+\w+"
    r"|(?<!\s)(export\s+)?(const|let|var)\s+\w+[^=]*=\s*(async\s*)?(\(|function|\w+\s*=>|\w+\()"
    r"|export\s+(const|let|default)\b"
    r"|(public|private|protected|static|async|get|set)\s+[\w#]+\s*\("
    r"|(app|router|server)\.(get|post|put|patch|delete|use)\("
)
_GO = r"func\s|type\s+\w+|package\s+\w+"
_RUST = (
    r"(pub(\([\w: ]+\))?\s+)?(async\s+|unsafe\s+|const\s+)*"
    r"(fn|struct|enum|trait|mod|type)\s+\w+|impl\b"
)
_RUBY = r"(def|class|module)\s+[\w.:]+"
_JVM = (  # Java, Kotlin, C#, Swift, Scala, PHP, Dart
    r"((public|private|protected|internal|static|final|abstract|sealed|open|override|data|async"
    r"|suspend|virtual|partial|readonly)\s+)*(class|interface|enum|record|struct|object|trait"
    r"|protocol|extension|namespace|fun|func|function|def)\s+\w+"
    r"|((public|private|protected|internal|static)\s+)+[\w<>\[\],.? ]+\s+\w+\s*\("
)
_C = (
    r"(struct|class|enum|union|namespace|typedef)\s+\w+|#define\s+\w+"
    r"|(?<!\s)[\w:*&<>]+[\s*&]+[\w:~]+\([^;]*$"
)
_SH = r"(function\s+)?[\w-]+\s*\(\)\s*\{?|function\s+\w+"
_SQL = r"(create|alter|drop)\s+(or\s+replace\s+)?(unique\s+)?\w+\s+"
_CSS = r"[.#@][\w-]+[^;]*\{"
_DOCKER = r"(FROM|EXPOSE|ENTRYPOINT|CMD|HEALTHCHECK|WORKDIR|COPY)\b"
_TF = r"(resource|module|variable|output|data|provider)\s+\""
_PROTO = r"(message|service|rpc|enum)\s+\w+"
_MD = r"#{1,3}\s+\S"
_MAKE = r"[\w./-]+\s*:(?!=)"

_BY_SUFFIX = {
    **dict.fromkeys((".py", ".pyi"), _PY),
    **dict.fromkeys((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"), _JS),
    **dict.fromkeys((".java", ".kt", ".kts", ".cs", ".swift", ".scala", ".php", ".dart"), _JVM),
    **dict.fromkeys((".c", ".h", ".cc", ".cpp", ".hpp", ".cxx", ".m", ".mm"), _C),
    **dict.fromkeys((".sh", ".bash", ".zsh"), _SH),
    **dict.fromkeys((".css", ".scss", ".less"), _CSS),
    **dict.fromkeys((".md", ".mdx", ".rst"), _MD),
    ".go": _GO, ".rs": _RUST, ".rb": _RUBY, ".sql": _SQL, ".tf": _TF, ".proto": _PROTO,
}  # fmt: skip
_BY_NAME = {"dockerfile": _DOCKER, "containerfile": _DOCKER, "makefile": _MAKE}
_PATTERNS = {p: re.compile(rf"\s*(?:{p})", re.I if p is _SQL else 0) for p in
             {*_BY_SUFFIX.values(), *_BY_NAME.values()}}  # fmt: skip

_CONFIG_SUFFIXES = {
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".env",
}  # fmt: skip
# `key: value`, `key = value`, `"key": value`, `[section]`; only the key is captured.
_CONFIG_KEY = re.compile(r"""^(\s*(?:-\s+)?)["']?([\w./@-]+)["']?\s*[:=]|^\s*(\[[^\]"']+\])\s*$""")


def outline(path: str, text: str, max_items: int = 40) -> list[str]:
    """Summarise a file as at most `max_items` short lines."""
    name = PurePosixPath(path)
    # Config first: `.env.example` and friends must never fall through to raw lines.
    if name.suffix.lower() in _CONFIG_SUFFIXES or name.name.lower().startswith(".env"):
        return _config_keys(text, max_items)

    source = _BY_NAME.get(name.name.lower().split(".")[0]) or _BY_SUFFIX.get(name.suffix.lower())
    items = _signatures(text, _PATTERNS[source], max_items) if source else []
    # Unknown language, or nothing matched: fall back to the first lines.
    return items or _head(text, min(max_items, 15))


def _signatures(text: str, pattern: re.Pattern, max_items: int) -> list[str]:
    items = []
    for line in text.splitlines():
        if pattern.match(line):
            # Keep one space of indent so methods read as nested under their class.
            indent = " " if line[:1].isspace() else ""
            items.append(indent + _clip(line.strip().rstrip("{:( ")))
            if len(items) == max_items:
                break
    return items


def _config_keys(text: str, max_items: int) -> list[str]:
    """Key names only. Values are dropped because config is where secrets live."""
    keys: dict[str, None] = {}  # insertion-ordered set
    for line in text.splitlines():
        if (m := _CONFIG_KEY.match(line)) and len(m[1] or "") <= 6:
            keys.setdefault(m[2] or m[3])
            if len(keys) == max_items:
                break
    return [_clip("keys: " + ", ".join(keys), 400)] if keys else []


def _head(text: str, max_items: int) -> list[str]:
    lines = (line.strip() for line in text.splitlines())
    return [_clip(line) for line in lines if line][:max_items]


def _clip(line: str, width: int = MAX_LINE) -> str:
    return line if len(line) <= width else line[: width - 1] + "…"
