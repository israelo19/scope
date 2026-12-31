# scope

Point a strong coding model at one task, and send it only the files that matter.

```console
$ scope "fix the docker healthcheck"
selected files:
  edit    services/api/Dockerfile            ~157 tok  Healthcheck targets port 8000 and /health, but the app serves 8080.
  context services/api/app/routes/health.py  ~58 tok  Defines the actual health endpoint path, /healthz, that the check must call.

The healthcheck calls port 8000 at `/health`, but uvicorn listens on 8080 and the route is
`/healthz`, so the check always fails. I corrected both in the `HEALTHCHECK` URL.

--- a/services/api/Dockerfile
+++ b/services/api/Dockerfile
@@ -4,5 +4,5 @@
 EXPOSE 8080
-HEALTHCHECK --interval=30s --timeout=3s CMD curl -f http://localhost:8000/health || exit 1
+HEALTHCHECK --interval=30s --timeout=3s CMD curl -f http://localhost:8080/healthz || exit 1
 CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
apply? [y/N] y
Applied to 1 file(s).
  shortlist claude-haiku-5-5  4,391 in  533 out  $0.0007
  confirm   claude-haiku-5-5  2,248 in  760 out  $0.0006
  worker    claude-opus-5-6  1,759 in  427 out  $0.0156
  total     ~$0.0169
```

You don't pick files, and no agent crawls your repo. A cheap model chooses a few files from a
map of the whole repo, a strong model writes the change, and you review a normal diff.

## Install

Needs Python 3.12 or newer. Built and tested on macOS.

```sh
git clone https://github.com/israelo19/scope.git
uv tool install ./scope     # or: pipx install ./scope
```

Then connect your own Claude API account. `scope` ships with no key, and your runs are billed to
you:

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

## Use

Run it anywhere inside a project. Describe the symptom or the change in plain words.

```sh
scope "page two of any list starts with the last row of page one"
scope "add a --json flag to the export command" --dry-run     # only show the chosen files
scope "rename the port setting" --files app.py settings.py    # choose the files yourself
scope "fix the login timeout" > fix.patch                     # save the diff, apply nothing
```

| Flag | Meaning | Default |
|---|---|---|
| `--model` | model that writes the change | `claude-opus-5-6` |
| `--selector-model` | model that picks the files | `claude-haiku-5-5` |
| `--budget TOKENS` | most file content to send to the worker | `60000` |
| `--files A B` | use these files and skip selection | |
| `--dry-run` | show the selected files and stop, with no worker call | |
| `--yes` | apply without asking | |

Put the task before `--files`, since that flag takes every name after it.

Every run ends with token counts and an estimated cost for each call.

### Settings per repo

Optional, in `.scope.toml` at the repo root. Flags win over it.

```toml
exclude = ["docs/", "*.generated.ts"]   # .gitignore patterns, on top of .gitignore itself
model = "claude-opus-5-6"
selector_model = "claude-haiku-5-5"
budget = 60000
```

## What leaves your machine

Your task, the map (paths, signatures, and key names from config files) and the contents of the
shortlisted files go to the Claude API. Nothing else does, and there is no server, index or
telemetry.

- Ignored files are never read.
- Files that look like secrets, such as `.env`, `*.pem`, `id_rsa` and `secrets.yaml`, are never read
  or sent unless you name one with `--files`.
- Config values and string constants are left out of the map. A file that gets *selected* is sent
  whole, so keep real secrets out of tracked files.

The model's output is treated as untrusted. It can only change files it was shown or create new
ones, only inside the repo and never in `.git`, and nothing is written until you confirm. Read
the diff before you say yes, and be careful with `--yes` on code you don't trust.

The default worker, Claude Opus 5.6, requires 30-day data retention. If your organization runs
under zero data retention, use `--model claude-opus-5-5`. If a safety check declines a request, the
API may finish it with another Claude model. The cost lines show which model answered.

## Limits

- One task, one change. It doesn't run your code or tests.
- Selection is strong but not perfect. See the measurements in [DESIGN.md](DESIGN.md). Use
  `--dry-run` to check it and `--files` to override it.
- Files over 1 MB, binary files, files that aren't UTF-8, and anything in `vendor/`, `third_party/`
  or `node_modules/` are left out. Each run prints how many. `--files` can still reach vendored
  code.
- In very large repos (10,000+ files) it misses more often, so check with `--dry-run` first.

## Develop

```sh
uv venv && uv pip install -e . pytest ruff
.venv/bin/pytest                         # no key needed, the API is mocked
.venv/bin/python evals/run_synthetic.py  # real API, about $0.10
```

MIT licensed. Issues and pull requests are welcome.
