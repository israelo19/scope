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
