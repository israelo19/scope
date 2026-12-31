import os
import subprocess

import pytest

from scope.patch import EditError, parse_changes, unified_diff, write_changes
from scope.repomap import read_source


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def edit(path, search, replace):
    return (
        f'<edit path="{path}">\n<search>\n{search}</search>\n'
        f"<replace>\n{replace}</replace>\n</edit>\n"
    )


def load(root, **contents):
    out = {}
    for name, text in contents.items():
        path = f"{name}.txt"
        (root / path).write_bytes(text.encode())
        out[path] = read_source(root, path)
    return out


def run(root, visible, answer):
    """Parse, prove `git apply` accepts the same diff, then write for real."""
    changes = parse_changes(answer, visible, root)
    check = subprocess.run(
        ["git", "-C", str(root), "apply", "--check", "-"],
        input=unified_diff(changes).encode(),
        capture_output=True,
    )
    assert check.returncode == 0, check.stderr.decode()
    write_changes(changes, root)
    return changes


@pytest.mark.parametrize(
    ("before", "search", "replace", "after"),
    [
        ("a\nb\nc\n", "b\n", "B\nB2\n", "a\nB\nB2\nc\n"),
        ("a\nb\nc\n", "b\n", "", "a\nc\n"),
        ("a\nb", "b\n", "B\n", "a\nB"),  # a missing final newline stays missing
        ("a  \nb\n", "a\n", "A\n", "A\nb\n"),  # trailing spaces may differ
        ("a\r\nb\r\n", "b\n", "B\n", "a\r\nB\r\n"),  # CRLF files stay CRLF
        ("x\x0cy\nb\n", "b\n", "B\n", "x\x0cy\nB\n"),  # form feed is not a line break in diffs
    ],
)
def test_edits_apply_and_match_git(repo, before, search, replace, after):
    run(repo, load(repo, f=before), "Some prose.\n" + edit("f.txt", search, replace))
    assert (repo / "f.txt").read_bytes() == after.encode()


def test_several_edits_create_and_delete(repo):
    visible = load(repo, a="1\n2\n3\n", b="old\n")
    os.chmod(repo / "a.txt", 0o755)
    answer = (
        edit("a.txt", "1\n", "one\n")
        + edit("a.txt", "3\n", "three\n")
        + '<create path="new/c.txt">\nhello\n</create>\n<delete path="b.txt"/>\n'
    )
    run(repo, visible, answer)
    assert (repo / "a.txt").read_text() == "one\n2\nthree\n"
    assert (repo / "a.txt").stat().st_mode & 0o777 == 0o755
    assert (repo / "new/c.txt").read_text() == "hello\n"
    assert not (repo / "b.txt").exists()


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (edit("a.txt", "x\n", "y\n"), "matches 2 places (lines 1, 3)"),
        (edit("a.txt", "x = 1\nyy\n", "z\n"), "closest lines"),
        (edit("a.txt", "", "z\n"), "empty <search>"),
        (edit("other.txt", "x\n", "y\n"), "was not provided"),
        ('<create path="a.txt">\nz\n</create>', "already exists"),
        ('<create path="../evil">\nz\n</create>', "outside the repository"),
        ('<create path="/tmp/evil">\nz\n</create>', "outside the repository"),
        ('<create path=".git/hooks/pre-commit">\nz\n</create>', "inside .git"),
        ('<edit path="a.txt">\n<search>\nx\n', "malformed"),
    ],
)
def test_bad_edits_are_rejected_and_nothing_is_written(repo, answer, message):
    visible = load(repo, a="x\ny\nx\n")
    with pytest.raises(EditError, match=".*") as caught:
        parse_changes(answer, visible, repo)
    assert message in str(caught.value)
    assert (repo / "a.txt").read_text() == "x\ny\nx\n"


def test_symlinked_folder_cannot_escape(repo, tmp_path_factory):
    (repo / "out").symlink_to(tmp_path_factory.mktemp("outside"))
    with pytest.raises(EditError, match="outside the repository"):
        parse_changes('<create path="out/x">\nz\n</create>', {}, repo)


def test_refuses_to_overwrite_a_file_that_changed(repo):
    visible = load(repo, a="1\n", b="1\n")
    changes = parse_changes(
        edit("a.txt", "1\n", "2\n") + edit("b.txt", "1\n", "2\n"), visible, repo
    )
    (repo / "b.txt").write_text("someone else's work\n")
    with pytest.raises(EditError, match="changed on disk"):
        write_changes(changes, repo)
    assert (repo / "a.txt").read_text() == "1\n"  # all or nothing
