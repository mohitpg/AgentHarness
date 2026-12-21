# AgentHarness

**A hosted multi-agent harness with a desktop app.**

Agents run in a Python backend on any OpenRouter model. A repository session
gets its own sandbox with a clone of your GitHub repo on a session branch, and
the desktop app keeps that branch in sync with a folder on your machine. Every
session is an append-only event log, so runs survive closed laptops, runner
crashes and redeploys.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it fits together.

## What you can do with it

- **Work on a repo.** Connect the GitHub App, pick a repo, and ask for a change.
  The agent reads, edits, runs tests in its sandbox, pushes to
  `agentharness/<session>`, and opens a pull request when asked.
- **Work alongside it locally.** Link a local clone: your commits reach the
  running agent, and its commits land in your folder.
- **Ask about documents and the web.** Upload PDFs, Markdown or text for hybrid
  search with citations; web search and fetch are built in.
- **Extend it.** Custom subagents and skills (in settings or in the repo's
  `.agentharness/`), remote MCP servers per project, external agents over A2A,
  and the platform itself exposed at `/a2a` with personal API tokens.
- **Stay in control.** Plan / auto / ask permission modes, approval cards for
  actions that leave the sandbox, a Stop button, and the full trace of tool calls
  and subagent activity.

## Quick start (local development)

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) (Postgres, Redis, OpenObserve,
  the egress proxy, and sandboxes)
- [Python 3.12](https://www.python.org/) and [uv](https://docs.astral.sh/uv/)
- [Node.js](https://nodejs.org/) (current LTS) and npm
- `make` (on Windows, run the commands from Git Bash or WSL)
- An [OpenRouter](https://openrouter.ai/) API key. [Serper](https://serper.dev/)
  is optional (web search).

### 1. Install

```bash
make install
make install-hooks   # optional: pre-commit hooks
make sandbox-image   # needed for repository sessions
```

### 2. Configure `.env`

Create `.env` in the repo root; the API, runner and Alembic all read it.

```ini
DATABASE_URL=postgresql+asyncpg://agentharness:agentharness@localhost:5433/agentharness
REDIS_URL=redis://localhost:6379/0

OPENROUTER_API_KEY=sk-or-...
MODEL_MAIN=<openrouter model id>

# openssl rand -hex 32, one each
SECRET_KEY=<random>
CREDENTIALS_KEY=<random>

GOOGLE_CLIENT_ID=<oauth client id>
GOOGLE_CLIENT_SECRET=<oauth client secret>

# Repository sessions on this machine
SANDBOX_PROVIDER=docker
```

| Variable | What it does |
|---|---|
| `MODEL_MAIN`, `MODEL_SUBAGENT`, `MODEL_COMPACT`, `MODEL_VISION` | OpenRouter model per role |
| `SERPER_API_KEY` | Web search |
| `CREDENTIALS_KEY` | Encrypts stored MCP/agent headers and project env (API and runner, same value) |
| `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_APP_PRIVATE_KEY` (or `_PATH`) | The GitHub App for repository sessions (contents and pull requests read/write; callback `<API>/github/callback`) |
| `SANDBOX_PROVIDER` | `none` (default: repo sessions refused), `docker`, or `k8s` (set by the Helm chart) |
| `SANDBOX_ALLOWLIST_NETWORK`, `SANDBOX_PROXY_URL` | The egress proxy for `allowlist` projects; defaults match `infra/docker-compose.yml`. Empty turns it off |
| `AUTH_ALLOWED_EMAILS` | Only these emails can sign in. Set it anywhere others can reach the API |
| `AUTH_ADMIN_EMAILS` | Emails given the admin role (empty: the first user) |
| `USER_SPEND_LIMIT_USD` | Per-user model spend limit over 30 days (0: none) |
| `RUN_MAX_TURNS`, `RUN_MAX_COST_USD`, `RUN_MAX_SECONDS` | Per-run limits |
| `EXTENSIONS_ALLOW_PRIVATE_URLS` | Runner, local only: allow MCP servers and agents on localhost or the LAN |
| `OTEL_ENABLED`, `OTEL_EXPORTER_OTLP_ENDPOINT` | Traces and metrics to OpenObserve (`http://localhost:5080/api/default`) |
| `OPENOBSERVE_EMAIL`, `OPENOBSERVE_PASSWORD` | Root user of the local OpenObserve |
| `AGENTHARNESS_API_URL` | Where the desktop app finds the API (default `http://localhost:8000`) |

> Never commit `.env`. It is git-ignored.

### 3. Start the infrastructure

```bash
make infra-up    # Postgres+pgvector (:5433), Redis, OpenObserve, egress proxy
make migrate
```

### 4. Run it

Each in its own terminal:

```bash
make api-dev       # http://localhost:8000
make runner-dev    # start more for more capacity
make desktop-dev
```

Sign in with Google in the desktop app and start a session.

| URL | What |
|---|---|
| http://localhost:8000/docs | API docs |
| http://localhost:8000/health | Health check |
| http://localhost:5080 | OpenObserve (traces, metrics, logs) |

## Everyday commands

`make help` lists everything. The common ones:

| Command | What it does |
|---|---|
| `make infra-up` / `infra-down` | Start / stop the Docker services (data kept) |
| `make infra-reset` | Stop **and wipe** the Docker volumes |
| `make migrate` / `make migrate-new MSG="..."` | Apply / create migrations |
| `make lint` / `make lint-fix` | ruff + ESLint |
| `make typecheck` | mypy + `tsc` |
| `make test` | pytest (queue tests need the migrated Postgres) |
| `make evals MODEL=<id>[,<id>]` | Run the eval suite in Docker sandboxes and print pass rate, turns, tokens and cost per model |

Sandbox egress: `allowlist` projects reach only the domains in
[`allowlist.txt`](infra/helm/agentharness/files/egress/allowlist.txt). Edit it and run
`docker compose -f infra/docker-compose.yml restart egress`.

On Windows, Postgres is on host port **5433** so it won't clash with a native
PostgreSQL, and the runner uses the selector event loop asyncpg needs.

## Project layout

```
apps/
  api/          FastAPI: auth, projects, sessions + event stream, RAG, GitHub, git proxy, /a2a
  runner/       Queue consumer: agent runs, indexing, sandbox cleanup
  desktop/      Electron + React client and git sync
packages/
  harness/      Agent loop, provider, context, tools, permissions, subagents, skills
  sandbox/      SandboxProvider protocol, Docker and Kubernetes backends
  store/        Models, migrations, event log, run queue
  schemas/      Event wire contract
  rag/ mcp/ github/ telemetry/
evals/          Fixture repos with hidden tests (make evals)
infra/
  docker-compose.yml   Local Postgres, Redis, OpenObserve, egress proxy
  docker/              api/runner Dockerfile and the sandbox image
  helm/                agentharness (api, runner, egress proxy, migrations), agentharness-data
                       (Postgres, Redis), agentharness-sandbox (sandbox permissions, network rules)
  gcp/                 GKE bootstrap and pause/resume scripts
.github/workflows/     CI, image builds, deploys, desktop builds, releases
```

The Python side is a [uv workspace](https://docs.astral.sh/uv/concepts/workspaces/),
so `uv sync --all-packages` installs everything.

## Deploying

The backend runs on GKE Autopilot with Helm, deployed by GitHub Actions:

| Trigger | What happens |
|---|---|
| Pull request | CI: ruff, pytest, desktop typecheck and lint |
| Push to `main` | CI → build `api`, `runner`, `sandbox` images → deploy to **dev** → dev desktop installers |
| Publish a release `vX.Y.Z` | Retag the tested images → deploy to **prod** → attach installers to the release |

Repository sessions run there in gVisor pods through GKE Agent Sandbox, so end
users need only the desktop app (plus git for the optional folder sync).

First-time cloud setup is one idempotent script, run from
[Cloud Shell](https://shell.cloud.google.com):

```bash
PROJECT_ID=<your-project> bash infra/gcp/bootstrap.sh
```

Its `summary` step prints the GitHub variables and secrets to set; see
[infra/gcp/README.md](infra/gcp/README.md) for the full list.

To build the desktop installer locally:

```bash
cd apps/desktop
npm run build
```
