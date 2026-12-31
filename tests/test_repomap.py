import subprocess

import pytest

from scope.repomap import build_map, find_root, read_source


def write(root, files):
    for path, content in files.items():
        full = root / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(content if isinstance(content, bytes) else content.encode())


@pytest.fixture(params=["git", "plain"])
def repo(request, tmp_path):
    """Every walker test runs both inside and outside a git repo."""
    if request.param == "git":
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def test_respects_nested_gitignore_and_noise(repo):
    write(repo, {
        ".gitignore": "*.tmp\n/generated/\n",
        "app/.gitignore": "local.py\n",
        "app/main.py": "x = 1\n",
        "app/local.py": "ignored\n",
        "local.py": "kept: the nested rule only covers app/\n",
        "generated/a.py": "ignored\n",
        "scratch.tmp": "ignored\n",
        "node_modules/pkg/index.js": "noise\n",
        "yarn.lock": "noise\n",
    })  # fmt: skip
    files = build_map(repo).files
    assert set(files) == {".gitignore", "app/.gitignore", "app/main.py", "local.py"}


def test_config_excludes(repo):
    write(repo, {"a.py": "1", "docs/b.md": "2"})
    assert set(build_map(repo, exclude=["docs/"]).files) == {"a.py"}


def test_sensitive_files_are_withheld_but_code_is_not(repo):
    write(repo, {
        ".env": "K=1", "conf/.env.production": "K=1", "tls/server.pem": "x", "id_rsa": "x",
        "secrets.yaml": "k: 1", ".env.example": "K=", "app/secrets.py": "def load(): ...",
    })  # fmt: skip
    result = build_map(repo)
    assert set(result.files) == {".env.example", "app/secrets.py"}
    assert result.skipped["sensitive"] == 5


def test_binary_huge_symlink_and_deleted_files_are_skipped(repo):
    write(repo, {"ok.py": "x", "logo.bin": b"\x89PNG\0\0", "latin.txt": b"caf\xe9"})
    write(repo, {"huge.json": "1" * 1_000_001})
    (repo / "link.py").symlink_to("/etc/hosts")
    assert set(build_map(repo).files) == {"ok.py"}
    assert read_source(repo, "gone.py") is None


def test_crlf_is_normalised_and_remembered(repo):
    write(repo, {"dos.txt": "a\r\nb\r\n", "mixed.txt": "a\r\nb\n"})
    files = build_map(repo).files
    assert (files["dos.txt"].text, files["dos.txt"].crlf) == ("a\nb\n", True)
    # Mixed endings are left exactly as they are, so writing back changes nothing else.
    assert (files["mixed.txt"].text, files["mixed.txt"].crlf) == ("a\r\nb\n", False)


def test_root_is_the_git_toplevel(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a/b").mkdir(parents=True)
    assert find_root(tmp_path / "a/b") == tmp_path.resolve()
