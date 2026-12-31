import json
import subprocess

import pytest

from scope.cli import main

FIX = """Port was wrong.

<edit path="app/server.py">
<search>
PORT = 80
</search>
<replace>
PORT = 8080
</replace>
</edit>
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for path, text in {
        "app/server.py": "PORT = 80\n",
        "app/health.py": "def health(): return 'ok'\n",
        "docs/salaries.md": "# Salaries\n",
        ".env": "TOKEN=hunter2\n",
    }.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_full_run_applies_the_change(repo, api, capsys):
    api.pick("app/server.py", "app/health.py")
    api.pick("app/server.py")
    api.reply(FIX)
    assert main(["fix the server port", "--yes"]) == 0
    assert (repo / "app/server.py").read_text() == "PORT = 8080\n"
    out, err = capsys.readouterr()
    assert out.startswith("diff --git a/app/server.py")  # stdout is only the diff
    assert "Port was wrong." in err and "total" in err


def test_requests_match_what_the_api_accepts(repo, api):
    api.pick("app/server.py")
    api.pick("app/server.py")
    api.reply(FIX)
    main(["fix the server port", "--yes"])
    shortlist, confirm, worker = api.requests
    assert shortlist["model"] == confirm["model"] == "claude-haiku-5-5"
    assert shortlist["output_config"]["format"]["type"] == "json_schema"
    assert worker["model"] == "claude-opus-5-6"
    assert worker["stream"] is True
    assert worker["thinking"] == {"type": "adaptive"}
    assert worker["fallbacks"] == "default"
    # The worker sees the chosen file and nothing from the others.
    sent = json.dumps(worker)
    assert "PORT = 80" in sent and "# Salaries" not in sent


def test_secrets_never_leave_the_machine(repo, api):
    api.pick("app/server.py")
    api.pick("app/server.py")
    api.reply("<need_files>\n.env\n</need_files>", FIX)
    main(["fix the TOKEN handling", "--yes"])
    assert "hunter2" not in json.dumps(api.requests)


def test_dry_run_stops_after_selection(repo, api, capsys):
    api.pick("app/server.py")
    api.pick("app/server.py")
    assert main(["fix the port", "--dry-run"]) == 0
    assert len(api.requests) == 2
    assert "app/server.py" in capsys.readouterr().out


def test_manual_files_skip_the_selector(repo, api, monkeypatch):
    monkeypatch.chdir(repo / "app")  # paths may be relative to the current folder
    api.reply(FIX)
    assert main(["fix the port", "--yes", "--files", "server.py"]) == 0
    assert len(api.requests) == 1


def test_without_a_terminal_nothing_is_applied(repo, api, capsys):
    api.reply(FIX)
    assert main(["fix the port", "--files", "app/server.py"]) == 0
    assert (repo / "app/server.py").read_text() == "PORT = 80\n"
    assert "--yes" in capsys.readouterr().err


def test_worker_can_ask_for_a_missing_file(repo, api, capsys):
    api.reply("<need_files>\napp/health.py\n</need_files>", FIX)
    assert main(["fix the port", "--yes", "--files", "app/server.py"]) == 0
    first, second = api.requests
    assert second["messages"][: len(first["messages"])] == first["messages"]  # append only
    assert second["messages"][1]["content"][0]["signature"] == "sig"  # thinking kept intact
    assert "def health()" in second["messages"][-1]["content"]
    assert "app/health.py" in capsys.readouterr().err


def test_worker_is_told_which_shortlisted_files_were_left_out(repo, api):
    api.pick("app/server.py", "app/health.py")
    api.pick("app/server.py")
    api.reply(FIX)
    assert main(["fix the port", "--yes"]) == 0
    prompt = api.requests[2]["messages"][0]["content"]
    section = prompt.split("<not_included>")[1].split("</not_included>")[0]
    assert "app/health.py: def health()" in section and "app/server.py" not in section


def test_failed_edit_is_repaired_once(repo, api):
    api.reply(FIX.replace("PORT = 80\n", "PORT = 81\n"), FIX)
    assert main(["fix the port", "--yes", "--files", "app/server.py"]) == 0
    assert "closest lines" in api.requests[1]["messages"][-1]["content"]
    assert (repo / "app/server.py").read_text() == "PORT = 8080\n"


def test_gives_up_cleanly_when_edits_never_match(repo, api, capsys):
    api.reply(*[FIX.replace("PORT = 80\n", "nope\n")] * 3)
    assert main(["fix the port", "--yes", "--files", "app/server.py"]) == 1
    assert (repo / "app/server.py").read_text() == "PORT = 80\n"
    err = capsys.readouterr().err
    assert "Nothing was written" in err and "total" in err  # spend is still reported


def test_invented_paths_are_ignored_and_reported(repo, api, capsys):
    api.pick("app/ghost.py", "server.py")  # the second is repaired to app/server.py
    api.pick("app/server.py")
    assert main(["fix the port", "--dry-run"]) == 0
    out, err = capsys.readouterr()
    assert "app/ghost.py" in err and "app/server.py" in out


def test_nothing_relevant_is_a_clear_error(repo, api, capsys):
    api.pick()
    assert main(["translate the opera"]) == 1
    assert "--files" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("stop", "message"),
    [
        ("refusal", "declined"),
        ("max_tokens", "ran out of room"),
        ("schema_enforcement_failed", "usable answer"),
        ("drop", "cut off"),  # a complete-looking edit from a dropped stream is not trusted
        ("stall", "Could not reach"),
    ],
)
def test_incomplete_answers_are_never_applied(repo, api, stop, message, capsys, monkeypatch):
    monkeypatch.setattr("scope.llm.SILENCE_LIMIT", 0.3)
    api.reply(FIX, stop=stop)
    assert main(["fix the port", "--yes", "--files", "app/server.py"]) == 1
    assert (repo / "app/server.py").read_text() == "PORT = 80\n"
    assert message in capsys.readouterr().err


def test_budget_drops_the_lowest_ranked_file(repo, api, capsys):
    (repo / "app/health.py").write_text("x = 1\n" * 200)
    api.pick("app/server.py", "app/health.py")
    api.pick("app/server.py", "app/health.py")
    assert main(["fix the port", "--dry-run", "--budget", "50"]) == 0
    assert "left out: app/health.py" in capsys.readouterr().out


def test_config_file_and_typos(repo, api, capsys):
    (repo / ".scope.toml").write_text('exclude = ["docs/"]\nselector_model = "claude-sonnet-5-6"\n')
    api.pick("app/server.py")
    api.pick("app/server.py")
    main(["fix the port", "--dry-run"])
    assert api.requests[0]["model"] == "claude-sonnet-5-6"
    assert "salaries" not in json.dumps(api.requests)
    (repo / ".scope.toml").write_text('excludes = ["docs/"]\n')
    assert main(["fix the port"]) == 1
    assert "Unknown setting" in capsys.readouterr().err


def test_missing_credentials_are_explained(repo, monkeypatch, capsys, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    assert main(["fix the port", "--files", "app/server.py"]) == 1
    assert "ant auth login" in capsys.readouterr().err
