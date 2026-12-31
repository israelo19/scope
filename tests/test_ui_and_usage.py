import os
import threading
from types import SimpleNamespace

import pytest

from scope import ui
from scope.cli import main
from scope.llm import Usage


def tokens(given, written, **extra):
    return SimpleNamespace(input_tokens=given, output_tokens=written, **extra)


def test_every_billed_fallback_attempt_is_counted():
    usage = Usage()
    attempts = [
        tokens(50_000, 20_000, model="claude-opus-5-6"),
        tokens(50_000, 0, model="claude-opus-5-5"),  # declined before writing anything
        tokens(50_000, 1_000, model="claude-opus-4-8"),
    ]
    last = tokens(50_000, 1_000, iterations=attempts)
    usage.add("worker", SimpleNamespace(model="claude-opus-4-8", usage=last))
    assert [c.model for c in usage.calls] == ["claude-opus-5-6", "claude-opus-4-8"]
    assert usage.cost == pytest.approx(0.6 + 0.275)


def test_dated_model_names_are_priced():
    usage = Usage()
    usage.add("x", SimpleNamespace(model="claude-haiku-4-5-20251001", usage=tokens(1000, 100)))
    assert usage.cost == pytest.approx(0.0015)


def test_long_prompts_use_the_higher_rate():
    usage = Usage()
    usage.add("x", SimpleNamespace(model="claude-haiku-5-5", usage=tokens(200_000, 0)))
    assert usage.cost == pytest.approx(0.1)


def test_unfinished_calls_are_mentioned(repo, api, capsys, monkeypatch):
    monkeypatch.setattr("scope.llm.SILENCE_LIMIT", 0.3)
    api.reply("text", stop="stall")
    assert main(["fix it", "--files", "a.py"]) == 1
    assert "may also be billed" in capsys.readouterr().err


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_missing_sign_in_profile_is_one_line(repo, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("HOME", str(repo))
    monkeypatch.setenv("ANTHROPIC_PROFILE", "no-such-profile")
    assert main(["fix it", "--files", "a.py"]) == 1
    assert capsys.readouterr().err.count("\n") <= 3


def test_untrusted_text_cannot_control_the_terminal(repo, capsys, monkeypatch):
    (repo / ".scope.toml").write_text('"\\u001b]52;c;aGk=\\u0007" = 1\n')
    assert main(["fix it"]) == 1
    assert "\x1b" not in capsys.readouterr().err

    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    painted = ui.paint_diff("+# tidy\r    evil()\n+\x1b[8mhidden\n")
    # Every added line is still visibly an added line.
    assert painted.count(ui.GREEN) == 2 and "\r" not in painted and "\x1b[8m" not in painted


def test_a_redirected_diff_is_never_offered_for_approval(monkeypatch, capsys):
    ours, theirs = os.openpty()
    monkeypatch.setattr("sys.stdin", os.fdopen(theirs))  # a terminal to type in, but no diff shown
    assert ui.confirm("apply? ") is False
    assert "apply? " not in capsys.readouterr().err
    os.close(ours)


@pytest.mark.parametrize(("typed", "applied"), [("y\n", True), ("n\n", False), ("\n", False)])
def test_keys_typed_before_the_question_do_not_count(monkeypatch, typed, applied):
    ours, theirs = os.openpty()
    monkeypatch.setattr("sys.stdin", os.fdopen(theirs))
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    os.write(ours, b"n\n" if applied else b"y\n")  # typed while the worker was thinking
    answer = threading.Timer(0.3, os.write, (ours, typed.encode()))
    answer.start()
    assert ui.confirm("apply? ") is applied
    answer.join()
    os.close(ours)
