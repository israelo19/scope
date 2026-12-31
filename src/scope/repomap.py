"""Walk the repo into a list of `SourceFile`s. Local only, no API cost."""

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pathspec

from .errors import ScopeError
from .outline import outline

MAX_FILE_BYTES = 1_000_000  # larger files are almost always data or generated
# Measured with the count_tokens API: 2.0 for path lists, 2.1 YAML, 2.3 TypeScript, 2.7 Python.
# Using the low end means an estimate rarely comes in under the real count.
CHARS_PER_TOKEN = 2.1

# Matches keywords but is never what you edit, even when it is committed.
NOISE = [
    *("node_modules/", "vendor/", "third_party/", ".venv/", "__pycache__/", ".git/"),
    *("*.min.js", "*.min.css", "*.map", "*.lock", "package-lock.json", "pnpm-lock.yaml", "go.sum"),
    *("*.snap", "*.svg", "*.csv", "*.tsv", "*.ipynb", "*.log", "*.pb.go", "*_pb2.py"),
]
# Build output. Only applied outside git, where a tracked `build/` can't vouch for itself.
UNTRACKED_NOISE = ["dist/", "build/", "target/", "venv/", ".next/", ".cache/", "coverage/"]

# Never read, listed or sent unless the user names the file with --files.
# Aimed at data files: `secrets.py` is code, `secrets.yaml` is not. Matched in lower case.
SENSITIVE = [
    *("*.env", ".envrc", ".env[-_.]*", "!.env.example", "!.env.sample", "!.env.template"),
    *("*.pem", "*.key", "*.p8", "*.p12", "*.pfx", "*.ppk", "*.jks", "*.keystore", "*.kdbx"),
    *("id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*.secret", "*.secrets"),
    *(".netrc", ".npmrc", ".pypirc", ".pgpass", ".htpasswd", ".git-credentials", ".dockercfg"),
    *("*.tfstate", "*.tfstate.*", "*.tfvars", "*.tfvars.json", "kubeconfig"),
    *("credentials", "!credentials/", "*credentials*.json", "credentials.y*ml", "credentials.ini"),
    *("secret*.json", "*secret.y*ml", "*secrets.y*ml", "secret*.y*ml", "secrets.toml"),
    *("client_secret*.json", "service[-_]account*.json", "serviceaccount*.json"),
]
# Why a file is not in the map, in words the user sees.
SENSITIVE_LOOKING = "sensitive-looking"
VENDORED = "excluded, vendored or generated"
UNREADABLE = "binary, over 1 MB or not UTF-8"


@dataclass
class SourceFile:
    path: str  # posix path relative to the repo root
    text: str  # line endings normalised to \n
    crlf: bool = False  # so edits can be written back in the file's own style
    outline: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.text)


@dataclass
class RepoMap:
    root: Path
    files: dict[str, SourceFile]
    skipped: dict[str, int]  # reason -> count, reported to the user


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 1


def find_root(start: Path) -> Path:
    """The enclosing git work tree, or `start` itself outside git."""
    out = _git(start, "rev-parse", "--show-toplevel")
    return Path(out.rstrip("\n")).resolve() if out else start.resolve()


def build_map(root: Path, exclude: list[str] | None = None) -> RepoMap:
    """Read and outline every text file that is not ignored, noise or sensitive."""
    sensitive = _spec(SENSITIVE)
    noise = _spec(NOISE + (exclude or []))
    files: dict[str, SourceFile] = {}
    skipped = dict.fromkeys((SENSITIVE_LOOKING, VENDORED, UNREADABLE), 0)

    for path in sorted(_list_files(root)):
        if sensitive.match_file(path.lower()):
            skipped[SENSITIVE_LOOKING] += 1
        elif noise.match_file(path):
            skipped[VENDORED] += 1
        elif (file := read_source(root, path)) is None:
            skipped[UNREADABLE] += 1
        else:
            file.outline = outline(path, file.text)
            files[path] = file
    return RepoMap(root, files, skipped)


def read_source(root: Path, path: str, max_bytes: int = MAX_FILE_BYTES) -> SourceFile | None:
    """Load one file, or None if it is missing, a symlink, binary or too large."""
    full = root / path
    try:
        # A symlink, or a file under a symlinked folder, could lead outside the repo.
        if os.path.realpath(full) != os.path.join(os.path.realpath(root), *path.split("/")):
            return None
        if not full.is_file() or full.stat().st_size > max_bytes:
            return None
        raw = full.read_bytes()
        if b"\0" in raw[:8192]:
            return None
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    crlf = "\r\n" in text and "\n" not in text.replace("\r\n", "")
    return SourceFile(path, text.replace("\r\n", "\n") if crlf else text, crlf)


def _list_files(root: Path) -> list[str]:
    # Git knows every ignore rule (nested, global, info/exclude), so ask it first.
    out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    paths = _walk(root) if out is None else dict.fromkeys(out.split("\0"))
    # Paths go into prompts one per line and in quotes, so skip names that would break that.
    return [p for p in paths if p and p.isprintable() and '"' not in p]


def _walk(root: Path) -> list[str]:
    """Outside git: honour each .gitignore for the directory it sits in."""
    found: list[str] = []
    specs: dict[str, pathspec.GitIgnoreSpec] = {}
    always = _spec(NOISE + UNTRACKED_NOISE)
    for folder, dirs, names in os.walk(root):
        base = Path(folder)
        if ".gitignore" in names:
            lines = (base / ".gitignore").read_text("utf-8", errors="replace").splitlines()
            specs[folder] = _spec(lines)

        def ignored(path: Path, suffix: str = "") -> bool:
            if always.match_file(path.relative_to(root).as_posix() + suffix):
                return True
            return any(
                spec.match_file(path.relative_to(d).as_posix() + suffix)
                for d, spec in specs.items()
                if path.is_relative_to(d)
            )

        # Prune in place so os.walk never descends into node_modules and the like.
        dirs[:] = [d for d in dirs if not ignored(base / d, "/")]
        found += [(base / n).relative_to(root).as_posix() for n in names if not ignored(base / n)]
    return found


def _spec(patterns: list[str]) -> pathspec.GitIgnoreSpec:
    return pathspec.GitIgnoreSpec.from_lines(patterns)


def _git(cwd: Path, *args: str) -> str | None:
    """Run git, or return None when `cwd` is not in a repo."""
    problem = "git is not installed"
    try:
        # File names are bytes and need not be UTF-8. A mangled one is skipped as missing.
        done = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, encoding="utf-8", errors="replace"
        )
        if done.returncode == 0:
            return done.stdout
        problem = done.stderr.strip()
    except FileNotFoundError:
        pass
    # Walking a real repo without git's ignore rules could send files the user meant to keep out.
    if any((folder / ".git").exists() for folder in (cwd, *cwd.parents)):
        raise ScopeError(f"This is a git repo, but git could not read it: {problem}")
    return None
