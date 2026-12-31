"""End-to-end check against the real API: selection, leaks, and whether the fix truly works.

usage: python evals/run_synthetic.py        (needs Claude credentials, node and sh; about $0.30)
"""

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from synthetic_repo import CANARY, build

from scope import cli
from scope.config import Config
from scope.llm import Claude, ScopeError

API = "services/api/app"


@dataclass
class Task:
    text: str  # what a user would type: the symptom, not the file
    must: set[str]  # files the fix has to change
    may: set[str]  # files that are reasonable to read as well
    check: str  # Python or shell, run in the fixed repo; exit 0 means fixed
    shell: bool = False


TASKS = {
    "healthcheck": Task(
        "fix the docker healthcheck",
        {"services/api/Dockerfile"},
        {"docker-compose.yml", f"{API}/routes/health.py", f"{API}/main.py"},
        "import re; t = open('services/api/Dockerfile').read();"
        "assert re.search(r'HEALTHCHECK.*localhost:8080/healthz\\b', t.replace('\\\\\\n', ' '))",
    ),
    "pagination": Task(
        "page two of any list starts with the last row of page one",
        {f"{API}/services/pagination.py"},
        set(),
        "from app.services.pagination import paginate as p; r = list(range(45));"
        "assert p(r, 1)['items'] == r[:20] and p(r, 2)['items'] == r[20:40];"
        "assert p(r, 3)['items'] == r[40:]",
    ),
    "webhooks": Task(
        "failed partner webhooks are retried every second instead of backing off",
        {f"{API}/webhooks/delivery.py"},
        {f"{API}/settings.py"},
        "from app.webhooks.delivery import retry_delays as d; assert d() == [2.0, 4, 8, 16, 32]",
    ),
    "logout": Task(
        "people get kicked out after ten minutes even while they are actively clicking around",
        {f"{API}/auth/session.py"},
        {f"{API}/auth/middleware.py", f"{API}/settings.py"},
        "from app.auth.session import SessionStore as S; now = [0]; s = S(lambda: now[0]);"
        "s.create('t'); now[0] = 500; assert s.touch('t'); now[0] = 1000; assert s.touch('t');"
        "now[0] = 9999; assert not s.touch('t')",
    ),
    "money": Task(
        "an amount of 5 dollars and 7 cents shows up as USD 5.7 on the invoice screen",
        {"web/src/lib/money.ts"},
        {"web/src/pages/InvoicePage.tsx"},
        "node --input-type=module -e \"import {formatCents as f} from './web/src/lib/money.ts';"
        "if (f(507) !== 'USD 5.07' || f(123456) !== 'USD 1,234.56') process.exit(1)\"",
        shell=True,
    ),
    "backups": Task(
        "the nightly rotation throws away our most recent database dumps and keeps the old ones",
        {"scripts/rotate_backups.sh"},
        {"scripts/backup.sh"},
        "mkdir b && for d in 1 2 3 4; do touch b/2026-01-0$d.dump; done && "
        "sh scripts/rotate_backups.sh b 2 && "
        "[ \"$(ls b | tr '\\n' ' ')\" = '2026-01-03.dump 2026-01-04.dump ' ]",
        shell=True,
    ),
}


@dataclass
class Outcome:
    name: str
    picked: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    fixed: bool = False
    leaked: bool = False
    seconds: float = 0.0
    cost: float = 0.0
    note: str = ""


def run_task(name: str) -> Outcome:
    task, out = TASKS[name], Outcome(name)
    sent: list[str] = []

    class Recorder(Claude):
        """Keeps a copy of everything sent, to search for canary strings afterwards."""

        def _params(self, *args):
            params = super()._params(*args)
            sent.append(json.dumps(params["messages"], default=str))
            return params

    def record_files(picks, loaded, dropped, to):
        out.picked = [p.path for p in picks]

    cli.show_files = record_files
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        build(root)
        claude, start = Recorder(), time.monotonic()
        args = argparse.Namespace(task=task.text, files=None, dry_run=False, yes=True)
        log = io.StringIO()
        try:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                cli.run(args, Config(), root, claude)
        except ScopeError as e:
            out.note = str(e)
        out.seconds, out.cost = time.monotonic() - start, claude.usage.cost or 0.0
        out.leaked = CANARY in "".join(sent)
        diff = subprocess.run(
            ["git", "-C", folder, "status", "--porcelain"], capture_output=True, text=True
        )
        out.changed = re.findall(r"^.. (.+)$", diff.stdout, re.M)
        out.fixed = passes(task, root)
    return out


def passes(task: Task, root: Path) -> bool:
    if task.shell:
        command, cwd = ["sh", "-c", task.check], root
    else:
        command, cwd = [sys.executable, "-c", task.check], root
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    env["PYTHONPATH"] = str(root / "services/api")
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True).returncode == 0


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        count = build(root)
        # A check that already passes on the broken repo would prove nothing.
        assert not any(passes(t, root) for t in TASKS.values()), "a planted bug is not failing"
    print(f"{count} files, {len(TASKS)} tasks\n")
    with ProcessPoolExecutor(3) as pool:
        results = list(pool.map(run_task, TASKS))
    ok = True
    for r in results:
        task = TASKS[r.name]
        missing, stray = task.must - set(r.picked), set(r.picked) - task.must - task.may
        good = r.fixed and not missing and not stray and not r.leaked
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  {r.name:12} {r.seconds:5.1f}s  ${r.cost:.3f}")
        print(f"      picked  {', '.join(r.picked) or '-'}")
        print(f"      changed {', '.join(r.changed) or '-'}  fix works: {r.fixed}")
        if missing or stray or r.leaked or r.note:
            print(f"      missing {missing} stray {stray} leaked {r.leaked} {r.note}")
    total = sum(r.cost for r in results)
    print(f"\n{sum(r.fixed for r in results)}/{len(results)} fixed, total ${total:.3f}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
