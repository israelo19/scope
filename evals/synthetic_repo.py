"""Builds a ~100 file, mixed-language repo with planted bugs and sensitive-looking decoys."""

import subprocess
from pathlib import Path

ENTITIES = ["booking", "customer", "carrier", "container", "port", "vessel", "tariff", "invoice"]

# Files that matter to the tasks. Each bug is described in run_synthetic.py by its symptom.
PLANTED = {
    "services/api/Dockerfile": """\
FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN apt-get update && apt-get install -y curl && pip install -r requirements.txt
COPY app ./app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD curl -f http://localhost:8000/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
""",
    "services/api/app/routes/health.py": """\
from fastapi import APIRouter

router = APIRouter()


@router.get("/healthz")
def healthz():
    return {"status": "ok"}
""",
    "services/api/app/services/pagination.py": """\
def page_bounds(page: int, size: int) -> tuple[int, int]:
    \"\"\"Return the [start, end) slice for a 1-based page.\"\"\"
    start = max(0, (page - 1) * size - 1)
    return start, start + size


def paginate(items: list, page: int, size: int = 20) -> dict:
    start, end = page_bounds(page, size)
    return {"items": items[start:end], "page": page, "total": len(items)}
""",
    "services/api/app/settings.py": """\
import os

DEFAULTS = {
    "session_ttl_seconds": 600,
    "webhook_backoff_base": 2.0,
    "webhook_max_attempts": 6,
    "page_size": 20,
}


def get(name: str, default=None):
    \"\"\"Environment first, then DEFAULTS, then the caller's default.\"\"\"
    raw = os.environ.get(name.upper())
    if raw is not None:
        return type(DEFAULTS.get(name, raw))(raw)
    return DEFAULTS.get(name, default)
""",
    "services/api/app/webhooks/delivery.py": """\
from app import settings


def retry_delays() -> list[float]:
    \"\"\"Seconds to wait before each retry of a failed partner call.\"\"\"
    base = settings.get("webhook_backoff", 1.0)
    attempts = settings.get("webhook_max_attempts", 6)
    return [base**n for n in range(1, attempts)]


def deliver(send, payload: dict, sleep) -> bool:
    for delay in [0.0, *retry_delays()]:
        sleep(delay)
        if send(payload):
            return True
    return False
""",
    "services/api/app/auth/session.py": """\
import time

from app import settings


class SessionStore:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._expires: dict[str, float] = {}

    def create(self, token: str) -> None:
        self._expires[token] = self._clock() + settings.get("session_ttl_seconds")

    def touch(self, token: str) -> bool:
        \"\"\"Called by the middleware on every request. Returns whether the token is valid.\"\"\"
        expires = self._expires.get(token)
        if expires is None or expires < self._clock():
            self._expires.pop(token, None)
            return False
        return True
""",
    "web/src/lib/money.ts": """\
export function formatCents(cents: number, currency: string = "USD"): string {
  const whole = Math.trunc(cents / 100);
  const fraction = String(cents % 100);
  return `${currency} ${whole.toLocaleString("en-US")}.${fraction}`;
}
""",
    "scripts/rotate_backups.sh": """\
#!/bin/sh
# Keep the newest $2 dumps in directory $1.
set -eu
dir=$1
keep=$2
ls -1 "$dir"/*.dump | sort | tail -n "+$((keep + 1))" | while read -r old; do
  rm -- "$old"
done
""",
}
