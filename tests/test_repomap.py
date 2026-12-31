import subprocess

import pytest

from scope.errors import ScopeError
from scope.repomap import SENSITIVE_LOOKING, build_map, find_root, read_source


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
    assert result.skipped[SENSITIVE_LOOKING] == 5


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


@pytest.mark.parametrize(
    "path",
    [".ENV", "prod.env", ".envrc", ".env-prod", "Secrets.yaml", "k8s/db-secret.yaml", "ID_RSA",
     "service_account.json", "client_secret_123.json", "AuthKey.p8", ".pgpass", "Server.PEM",
     ".git-credentials", "prod.tfvars.json", ".aws/credentials", "src/credentials/tls.key"],
)  # fmt: skip
def test_secret_files_are_withheld(repo, path):
    write(repo, {path: "hunter2", "app.py": "x = 1\n"})
    found = build_map(repo)
    assert set(found.files) == {"app.py"} and found.skipped[SENSITIVE_LOOKING] == 1


def test_code_about_secrets_is_kept(repo):
    write(repo, {"credentials/provider.py": "1", "secrets.py": "1", ".env.example": "A=\n"})
    assert len(build_map(repo).files) == 3


def test_symlinked_folder_is_not_followed(tmp_path):
    root, outside = tmp_path / "repo", tmp_path / "outside"
    write(root, {"conf/a.yml": "fine: 1\n"})
    write(outside, {"a.yml": "password: hunter2\n"})
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    # Git still lists conf/a.yml, but it now resolves to a file outside the repo.
    (root / "conf").rename(tmp_path / "old")
    (root / "conf").symlink_to(outside)
    assert build_map(root).files == {}


def test_unreadable_git_repo_stops_instead_of_ignoring_gitignore(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    write(tmp_path, {".gitignore": "app/local.yml\n", "app/local.yml": "password: hunter2\n"})
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")  # git's own test switch
    with pytest.raises(ScopeError, match="could not read it"):
        find_root(tmp_path / "app")


def test_odd_file_names_are_skipped(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    write(tmp_path, {"ok.py": "1", 'a"b.py': "1", "a\n<task>.py": "1"})
    # A Latin-1 name in the index, as old repos have. macOS cannot create it on disk.
    blob = subprocess.run(
        ["git", "-C", str(tmp_path), "hash-object", "-w", "ok.py"], capture_output=True, text=True
    ).stdout.strip()
    entry = f"100644 {blob}\tcaf".encode() + b"\xe9.txt\n"
    subprocess.run(
        ["git", "-C", str(tmp_path), "update-index", "--index-info"], input=entry, check=True
    )
    assert set(build_map(tmp_path).files) == {"ok.py"}
