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
