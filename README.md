# tinyCRM

A single-operator CRM for self-employment: contacts, organizations, deals,
tasks, interactions, projects, documents and a watch list of sources to sweep.

- **[FEATURES.md](FEATURES.md)** — what it does, the API surface, and the rules
  worth knowing before changing anything.
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — goals, scope, and how work is tracked.
- **[GitHub Issues](https://github.com/Niecke/tiny-crm/issues)** — what is still open, and in what order.
- **[deploy/README.md](deploy/README.md)** — how it reaches the cluster.

This file is the how-to-run-it half.

## Local Development

### Setup Python

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh

cd backend
cp .env.example .env          # then edit secrets if needed
uv sync                       # ← this is your "pip install"
```

### Dependency cooldown

uv ignores package versions published less than 2 days ago (`exclude-newer`
under `[tool.uv]` in `backend/pyproject.toml` and `mcp/pyproject.toml`), so
`uv lock`, `uv add` and `uv lock --upgrade` cannot pick up a release that
is only hours old. Keep the value equal to `minimumReleaseAge` in
`renovate.json`. Installing from the lock (`uv sync --frozen`, as CI and Docker
do) resolves nothing and is not affected.

For a security fix that cannot wait, exempt that one package in the project's
`pyproject.toml`:

```toml
[tool.uv]
exclude-newer-package = { <package> = false }
```

Add the line to the existing `[tool.uv]` table, run
`uv lock --upgrade-package <package>` and commit `pyproject.toml` and `uv.lock`
together. Once the release is more than 2 days old, remove the line and run
`uv lock` again; removing it earlier downgrades the package. Use the setting,
not the `--exclude-newer-package` command-line flag: the next plain `uv lock`
undoes the flag.

### Run service

Run the database server and the local S3 fixture (Versity Gateway)
```bash
podman-compose up -d
```

Apply schema migrations via alembic locall
```bash
cd backend 
uv run alembic upgrade head
```

Create new alembic migration
```bash
uv run alembic revision --autogenerate -m "add phone to contacts"
```

Run the backend locally
```bash
cd backend
uv run uvicorn app.main:app --reload --log-config log_config.json --no-access-log
```

The backend logs one JSON object per line. Every line has `timestamp`,
`timestamp_str`, `log_level`, `logger` and `message`, plus `exception` when
there is a traceback. The app writes one access line per request
(`"logger": "app.access"`, see `backend/app/access_log.py`); uvicorn's own is
switched off by `--no-access-log`. Access lines carry the request as fields of
their own:

```json
{"timestamp": 1791542947, "timestamp_str": "2026-10-09T10:49:07.656789+00:00", "log_level": "INFO", "logger": "app.access", "message": "GET /contacts/ 200", "source_ip": "10.42.0.1", "source_port": 38084, "http_method": "GET", "http_path": "/contacts/", "http_query": "search", "http_version": "1.1", "http_status": 200, "http_duration_ms": 12.47, "http_user_agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"}
```

`http_query` is there only when the request has a query string, and holds the
parameter names only, each once, joined by `&`; values are never logged, and an
unusual name is written as `***`. Behind the ingress `source_ip` is the
browser's address, not the proxy's, as long as `FORWARDED_ALLOW_IPS` covers the
proxy; such a line has no `source_port`, because `X-Forwarded-For` does not
carry one.

`http_duration_ms` is the time from the request reaching the app to the last
byte of the response being handed to the server, CORS and the login throttle
included. `http_user_agent` is the `User-Agent` header, cut to 512 characters,
and is left out when the request has none. A request whose handler raised is
still logged, with `http_status` 500.

Run the React client locally (see [frontend-next/README.md](frontend-next/README.md))
```bash
cd frontend-next
npm install
npm run dev
```

Agents read tinyCRM through the API tokens on the account page and the MCP server in
[mcp/](mcp/README.md).

## Full stack (test)
Containers are build each time to get latest code changes. The commands need a podman-compose
that honours `--no-deps` on `up`; they were run with 1.6.0
(`uv tool install podman-compose==1.6.0`). The 1.0.6 that Ubuntu 24.04 packages does not.

```bash
podman-compose -f compose.full.yml build backend && \
  podman-compose -f compose.full.yml build migrate && \
  podman-compose -f compose.full.yml build worker && \
  podman-compose -f compose.full.yml up -d db redis s3 && \
  until podman-compose -f compose.full.yml exec -T db pg_isready -h 127.0.0.1 -U crm -d crm; do sleep 1; done && \
  podman-compose -f compose.full.yml run --rm s3-init && \
  podman-compose -f compose.full.yml run --rm migrate && \
  podman-compose -f compose.full.yml up -d --no-deps --force-recreate backend worker
```

The stack has no client. Run it with `npm run dev` in `frontend-next/` and open
`http://localhost:5173/`: the dev server proxies `/api` to `http://localhost:8000`
(`frontend-next/vite.config.ts`), the port this stack publishes. The stack also uses host ports
5432 and 9000, like `compose.yml`, so stop the dev stack first. The two files share their data
volumes too, so this stack's migrations and test writes land in your dev database and bucket; to
keep them apart, add `-p tinycrm-full` to every `podman-compose` command above.

The `migrate` service runs `alembic upgrade head` once and exits; `backend`
waits for it to succeed, and for `s3-init`, which creates the bucket. The two run in the
foreground above, `migrate` once Postgres accepts connections, and `--no-deps` then starts `backend` and `worker` without them, because
Podman 4.9 cannot start a container that depends on an exited one-shot job. Migrations no
longer run from the backend image's `CMD` — under a rolling update every starting replica
would race the same migration — so the Helm chart runs them as a pre-upgrade hook and
compose runs them as this one-shot service.

The `worker` service is the same backend image started as `python -m app.worker`:
it runs what the API defers instead of doing in the request, the password-reset
mail first. `podman-compose -f compose.full.yml exec backend python -m app.cli ping-worker`
tells whether it is taking jobs.

Shutdown again
```bash
podman-compose -f compose.full.yml down
```

## Git Stuff

```bash
#!/usr/bin/env bash
set -e

echo ">>> ruff (backend)"
cd backend
.venv/bin/ruff check .
.venv/bin/ruff format --check .
cd ..

echo ">>> oxlint (frontend-next)"
cd frontend-next
npm run lint
```
## Tests

The backend suite needs a Postgres to talk to — it creates a scratch database per run and
drops it afterwards. Unit tests (config guard, login throttle, upload guards) run without
one; everything that touches a router does not.

### Test database

`compose.test.yml` starts a Postgres made for this and nothing else:

- **Its own name and port.** Project `tinycrm-test`, container `tinycrm-test-db`, port
  `55433` on `127.0.0.1` only. It runs next to the dev stack (`compose.yml`, port 5432),
  the CI rehearsal (`compose.ci.yml`) and other projects' Postgres containers.
- **In memory.** The data directory is a `tmpfs`; nothing touches the disk.
- **No crash safety.** `fsync=off`, `synchronous_commit=off`, `full_page_writes=off`,
  `checkpoint_timeout=1h`. A crash, a reboot or `down` loses everything, which is the
  point: it only ever holds the suite's scratch databases.
- **Bounded.** The tmpfs is 2 GB and `max_wal_size=256MB` keeps the WAL, which lives in
  the same RAM, from filling it; a parallel run peaks around 500 MB. With the default
  1 GB WAL limit a 1 GB tmpfs ran full and the server shut down mid-run.
- **Same image** as the dev stack and CI (Renovate keeps the digests in step).

```bash
podman-compose -f compose.test.yml up -d      # start; ready within a few seconds
podman exec tinycrm-test-db pg_isready -U crm -d postgres   # "accepting connections"
podman-compose -f compose.test.yml down       # stop and throw the data away
```

`TEST_DATABASE_URL` defaults to `postgresql+asyncpg://crm:crm@localhost:55433/postgres`, this
server. The database it names is only used to issue `CREATE DATABASE`, never written to.
To use the dev stack's Postgres instead, set
`TEST_DATABASE_URL=postgresql+asyncpg://crm:crm@localhost:5432/postgres`.

### Running

```bash
cd backend && uv run pytest -n auto           # all tests, one worker per core
cd backend && uv run pytest tests/test_contacts.py         # one file, serially
cd backend && uv run pytest -n auto --cov=app # with a coverage summary

cd frontend-next && npm test                  # Vitest unit tests
cd frontend-next && npm run test:coverage     # with a coverage report
```

Each pytest-xdist worker gets its own scratch database. Its schema is built once, from
the models, when the worker starts; every test then begins with one
`TRUNCATE … RESTART IDENTITY CASCADE` over all model tables. If the tests leave the
schema different from how it started (a table, type, function, extension, constraint,
trigger or column), the session fails and lists the difference. The full suite
takes about 3 minutes with `-n 2` on a shared 4-vCPU server.

CI runs the same setup, in two parallel jobs (`backend-test-split`, group 1 and 2). Each has
its own Postgres service container (data on a `tmpfs`, the "Tune Postgres for tests" step applies
the same settings) and runs its half of the suite with `-n auto`.
[pytest-split](https://github.com/jerry-git/pytest-split) balances the halves by the test
durations in `backend/.test_durations`. A new test needs no entry (it is assumed to take the
average). Refresh the file when the two jobs' `Test` steps drift clearly apart:

```bash
cd backend && uv run pytest -q -n 2 --store-durations --clean-durations
```

To run one half locally: `uv run pytest -n auto --splits 2 --group 1 --splitting-algorithm least_duration`.

In Claude Code, `/backend-tests` starts the test database if it is not running, runs the
lint, type and test checks CI runs, and reports what failed.

What the backend suite covers: cross-user isolation for every owned resource (read,
change, delete, list, and anonymous access — table-driven in
`tests/test_cross_user_isolation.py`, add a row when a router is added), CRUD round-trips
and validation per router, the deal pricing and stage rules, task recurrence, the watch
sweep and its cadence, the briefing windows, the login and password-change flows, and the
pure helpers. S3 is faked in memory for the document tests; the real S3 round-trip is
`ci/smoke.sh`. `uv run mypy app tests` must also be clean — it is a CI gate.

## The morning briefing

Overdue tasks, today's plan, the sources due to be swept and the people still
waiting to be written to, sent by mail or posted to Slack on weekday mornings — the same
information the dashboard's "Upcoming" panel holds, pushed, so it is visible
without an open browser tab. A waiting capture is the one thing here with no due
date and no other way to resurface, which is why it is in the message at all.

`backend/app/briefing.py` gathers and renders it, and the worker sends it
(`app/jobs/briefing.py`): by mail, in Slack or both, as each user chooses
under **Notifications** on the account page. Mail is the default. The same page
has the Monday **outreach digest** (a mail with last week's letters, replies and
conversations, and how far the work gets) and a "Send now" button for each. A
failed delivery is a failed job on the System page. `scripts/send_briefing.py`
renders or posts the Slack message by hand. There is no scheduler inside the
API: a loop in the API would fire once per replica.

```bash
cd backend
uv run python scripts/send_briefing.py --dry-run   # print the Slack message, send nothing
uv run python scripts/send_briefing.py             # post to Slack; needs SLACK_WEBHOOK_URL
```

Settings, all in `.env.example`: `SCHEDULED_BRIEFINGS_ENABLED` (off by default,
so a local worker never mails anyone), `BRIEFING_SCHEDULE` and
`WEEKLY_DIGEST_SCHEDULE`, `SLACK_WEBHOOK_URL` (Slack → Apps → Incoming
Webhooks; for the users who chose Slack), the Brevo settings for mail,
`BRIEFING_TIMEZONE` and `APP_URL` for the links.

**`BRIEFING_TIMEZONE` is not cosmetic.** The task form files a due date as
23:59 local, which is 21:59Z in summer — so a briefing that computed "today"
in UTC would put a task due tonight in tomorrow's message. The day boundary is
the operator's, and the window is 23 or 25 hours long across a DST switch.

One webhook, one channel, so every user's Slack briefing lands in the same
place. That is the single-operator shape this app is built for; mail goes to
each user's own address.

## CI/CD

Work happens on `feat/*` branches; `main` is what ships. The pipeline workflows:

**`.github/workflows/ci.yml`** — on a pull request into `main`:

1. **Backend lint** (`ruff check`, `ruff format --check`, `mypy`) and **Backend test split 1/2**
   (`pytest -n auto` on half of the suite each, against an in-memory Postgres service
   container, see [Test database](#test-database)) run in parallel. **Backend tests** is the one
   required backend check: it combines the two coverage files and JUnit reports, uploads them, and fails
   unless lint and both splits passed. **Frontend checks** lints and
   type-checks the React client in `frontend-next/` (#122) with `npm run lint` and
   `npm run build`, and fails when its generated API types no longer match the backend's
   OpenAPI schema, and runs its Vitest unit tests. A backend test also fails when the
   committed CrowdSec allowlist (`charts/tinycrm/files/crowdsec-appsec-rules.yaml`) no longer
   matches the app's routes, the React routes or `frontend-next/public/`.
   **MCP server checks** runs `ruff`, `mypy` and `pytest` in `mcp/`, alongside the backend
   and frontend checks. **Flux entry points** (renders the entry points under `deploy/flux/`
   and checks them) and **Helm chart** (lints, renders and checks `charts/tinycrm/`) run on
   every pull request.
2. **Test report** — renders the backend suite into a table (passed/failed/skipped, line
   coverage, duration) via `ci/pr_report.py`, writes it to the job summary and keeps a single
   updated comment on the PR, so results are readable without opening the run. Runs even when
   a suite failed, and lists the failing test names.
3. **Build backend** / **Build frontend** / **Build backup** — only if **Backend tests** and
   **Frontend checks** pass; the MCP, Flux and Helm checks do not gate the builds. The `frontend` image is built from `frontend-next/`. Images are pushed
   as `ci-<short-sha-of-the-PR-head>`; the PR head sha, not the ephemeral merge commit, is
   also baked in as `GIT_COMMIT`.
4. **Image scan** — Trivy on the three pushed images. It reports HIGH and CRITICAL findings
   that have a fix, in the job summary and a PR comment; findings never block the merge.
5. **Integration test** — starts those exact images with Postgres and the S3 fixture from
   `compose.ci.yml` and runs `ci/smoke.sh`: health, matching versions across the backend
   and the frontend, the React bundle with its SPA fallback, a real 404 for missing assets
   and the redirect from the old `/next` paths, admin creation, login, a 401 for anonymous
   requests, a contact round-trip through Postgres and a document round-trip through S3.
   The worker runs next to the API from the same image and has to answer a ping on every
   queue, which covers the job queue's migration and the worker process without a mail provider.
   The backend runs with `ENVIRONMENT=production` and generated secrets, so the run also
   proves the production startup guard passes on a properly configured instance.
   The application containers run with the chart's hardening (uid 10001, read-only root
   filesystem, no capabilities, no new privileges), so an image that cannot run that way
   fails here.

When no application code changed, **Detect code changes** makes CI skip the tests, checks, report,
builds, image scan and integration test. Flux entry points and Helm chart still run, and a skipped
job satisfies its required check.

Only `pull_request` and `workflow_dispatch` trigger it. While a PR is open, every push to its
branch fires `synchronize`, so a `push` trigger would just run the whole pipeline twice per
commit. Open the PR as a **draft** when work starts and its commits are covered from the
first push. `workflow_dispatch` runs the tests and checks on demand (a manual run has no PR
head to tag images with, so it stops there).

**`.github/workflows/promote.yml`** — on merge to `main`, resolves the merged PR's head sha
and re-tags the already-tested images with `sha-<short-main-sha>` via
`docker buildx imagetools create`. Nothing is rebuilt, so the digest that passed the
integration test is the digest that deploys.

### Versions and releases

Pull requests merge as **squashes**, and the **pull request title** is the commit that
lands on `main`. It must be a [conventional commit](https://www.conventionalcommits.org/)
— `.github/workflows/commitlint.yml` checks it on every title edit:

| Pull request title | Release | `1.4.2` becomes |
|---|---|---|
| `fix: promote skips missing backup image` | patch | `1.4.3` |
| `feat: morning briefing cronjob` | minor | `1.5.0` |
| `feat!: drop the v1 contacts endpoint` | major | `2.0.0` |
| `chore(deps): bump postgres digest` | none | `1.4.2` |
| `docs: rewrite the deploy README` | none | `1.4.2` |

Allowed types: `build`, `chore`, `ci`, `docs`, `feat`, `fix`, `perf`, `refactor`,
`revert`, `style`, `test`. Renovate's `chore(deps):` / `fix(deps):` titles already fit.
Anything that ships inside an image — the Dockerfile base images, the backend's
`[project] dependencies`, npm `dependencies` in `frontend-next/` — is `fix(deps)` and cuts a patch release;
CI actions, compose files and dev dependencies stay `chore(deps)` and do not.

**`.github/workflows/release-please.yml`** keeps one release pull request open against
`main`. It bumps a single version for the whole product — `version.txt`,
`backend/pyproject.toml` and `uv.lock`, and both `version` and
`appVersion` in `charts/tinycrm/Chart.yaml` — and prepends the changes to `CHANGELOG.md`.
Merging it tags `vX.Y.Z` and publishes the GitHub Release. Never bump those versions by
hand; the files are listed in `release-please-config.json`.

`main` is protected by the `protect_main` ruleset, kept in
[`.github/ruleset/protect_main.json`](.github/ruleset/protect_main.json): squash merges
only, linear history, no force pushes or deletion, and the required checks listed there:
Backend tests, Frontend checks, MCP server checks, Flux entry points, Helm chart, Test
report, Build backend, Build frontend, Build backup, Integration test and `commitlint`.
Lint and the test splits count through Backend tests; Image scan is not required. Direct
pushes are disallowed — a commit that never went through a PR has no image to promote. The
one bypass is deploy keys: promote pushes its `Deploy <sha>` commit over SSH with the
`DEPLOY_KEY` secret, because a personal repository cannot exempt the GitHub Actions app from
a ruleset. A job added to `ci.yml` that should block a merge has to be added to that file, or
it can go red without blocking one. The file is not applied automatically; after changing it:

```bash
gh api -X PUT repos/Niecke/tiny-crm/rulesets/22081158 --input .github/ruleset/protect_main.json
```

### Running the integration test locally

```bash
# against images already in the registry
IMAGE_TAG=ci-abc1234 ci/smoke.sh

# against locally built images, next to a running dev stack
podman build --build-arg GIT_COMMIT=local -t localhost/tinycrm-ci/backend:test ./backend
podman build --build-arg GIT_COMMIT=local -t localhost/tinycrm-ci/frontend:test ./frontend-next
COMPOSE_CMD=podman-compose PULL_POLICY=never \
  REGISTRY=localhost/tinycrm-ci IMAGE_TAG=test EXPECTED_COMMIT=local \
  BACKEND_PORT=8100 FRONTEND_PORT=8180 ci/smoke.sh
```

The CI stack uses its own Compose project name (`tinycrm-ci`), so it does not touch the
containers from `compose.full.yml`.
