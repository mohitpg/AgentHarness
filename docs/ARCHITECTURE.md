# AgentHarness architecture

AgentHarness is a hosted multi-agent harness. Agents run in the Python backend,
each repository session gets its own sandbox, and the desktop app is a UI plus
two-way git sync with a folder on the user's machine.

```
Desktop (Electron): UI + git sync ──git──► GitHub ◄──────────────┐
   │ REST + SSE                                                  │
API (FastAPI, stateless, N replicas)                             │
   auth · projects · sessions · event stream · GitHub App · git proxy · /a2a
   │                                                             ▲
Postgres: event log + run queue + pgvector   Redis: live deltas, cancel
   │                                                             │
Runner (asyncio, N replicas): agent loop, subagents, indexing    │ git fetch/push
   │ SandboxProvider.exec/read/write                             │ (via the API's
Sandbox container per session: /workspace clone, shell, tests ───┘  git proxy)
```

The loop, the sandbox and the session log are separate. If a runner dies,
another rebuilds the run from the log. If a sandbox is gone, a new one is
created and the session branch is cloned into it again. Secrets never enter the
sandbox.

## Code map

| Path | What |
|---|---|
| `apps/api` | FastAPI: auth (Google), projects, sessions, messages, approvals, the SSE event stream, documents (RAG), attachments, GitHub App connect flow and git proxy, MCP/agent/definition settings, personal API tokens, `/a2a` |
| `apps/runner` | Claims runs from the queue and executes them: agent runs (`agent.py`), document indexing, sandbox GC and idle cleanup (`cleanup.py`) |
| `apps/desktop` | Electron + React. One event reducer per session (`useSession`), approval cards, Changes panel, git sync (`electron/gitsync.ts`) |
| `packages/harness` | The agent loop, OpenRouter provider, model catalog, context building and compaction, tools, permissions, subagents, skills and hooks, URL guard |
| `packages/sandbox` | `SandboxProvider` protocol; Docker and in-memory backends |
| `packages/store` | SQLAlchemy models, Alembic migrations, the event log, the run queue, credential encryption, git tokens |
| `packages/schemas` | The event wire contract shared by the API, runner and desktop |
| `packages/rag` | Loaders, chunking, fastembed embeddings, pgvector hybrid search, reranker |
| `packages/mcp` | `MCPManager`: remote MCP servers over streamable HTTP |
| `packages/github` | GitHub App client (installation tokens, repos, pull requests) |
| `packages/telemetry` | OpenTelemetry setup and the model-call span helper |
| `evals/` | Fixture repos with hidden tests, run through the real harness |
| `infra/` | Docker Compose (local), Dockerfiles, egress proxy, Helm charts, GKE bootstrap |

## Data model

- `users`, `refresh_tokens`: Google sign-in, rotating refresh tokens.
- `projects`: the isolation boundary. Optional GitHub repo, default branch,
  instructions, setup script, sandbox network mode, encrypted env, permission rules.
- `sessions`: status, model, permission mode, base and work branch, sandbox id,
  `last_seq`, token and cost totals.
- `events`: the append-only session log, primary key `(session_id, seq)`, with
  `run_id`, `agent_id`, `type` and a JSONB payload. Chat history, tool calls,
  approvals, subagent activity and compaction summaries all live here.
- `runs`: the queue. Kind (`agent`, `index_document`, `sandbox_gc`), status,
  attempt, lease owner and expiry, cancel flag. A partial unique index allows
  one active agent run per session.
- `attachments`, `github_installations`, `mcp_servers`, `a2a_agents`,
  `definitions` (custom subagents and skills), `api_tokens`, `rag_documents`,
  `rag_chunks`.

## Run lifecycle

- **Claiming:** `FOR UPDATE SKIP LOCKED`, a 60 s lease renewed every 15 s. Every
  event append checks lease owner and attempt, so a stalled runner can't write
  after another took the run over.
- **Input:** `POST /sessions/{id}/messages` appends `user.message` and queues a
  run if none is active. A running loop picks up new messages between steps
  (steering). Finishing a run locks the session row and re-checks for unread
  messages, so none is lost.
- **Streaming:** `GET /sessions/{id}/events?after=seq` is SSE. The API subscribes
  to Redis, replays from Postgres, then tails, de-duplicating by `seq`. Token
  deltas go through Redis only; finished messages are durable. Any API replica
  can serve any stream.
- **Resume:** on rebuild, an unanswered read-only tool call is re-run, an
  unanswered mutating call gets an "interrupted, check state" result, and an
  unanswered `task` call resumes the child from its own events.
- **Approvals:** the loop waits up to 10 minutes, then parks the run as
  `awaiting_input` and frees its slot. Answering queues a new run.
- **Stop:** `POST /sessions/{id}/interrupt` sets the cancel flag and publishes
  on Redis; the runner stops mid-stream.

## Harness

- **Provider:** OpenRouter through the OpenAI SDK, any model, one per role
  (`MODEL_MAIN`, `MODEL_SUBAGENT`, `MODEL_COMPACT`, `MODEL_VISION`). Context size,
  tool and vision support come from OpenRouter's model list.
- **Loop:** stream → append the message → run tool calls (read-only ones in
  parallel, mutating ones in order) → repeat. Stops on no tool calls, cancel,
  or a turn, cost or time limit, and catches repeated identical calls.
- **Tools:** `bash`, `read`, `write`, `edit`, `glob`, `grep`, `web_search`,
  `web_fetch`, `knowledge_search`, `view_image`, `todo_write`, `ask_user`,
  `skill`, `task`, `create_pull_request`, `call_agent`, plus MCP tools.
- **Context:** a stable, cacheable prefix (system prompt, tools, project and repo
  instructions, skill index). Near the window limit, old tool results are
  cleared first, then the history is summarised into `context.compacted`.
- **Permissions:** `plan` (read-only), `auto` (default) and `ask`. In `auto`,
  sandboxed edits and commands run freely; actions that leave the sandbox (PRs,
  MCP writes, external agents) ask. Per-project allow/ask/deny rules override.
- **Subagents and skills:** Markdown definitions (built in, project settings, or
  the repo's `.agentharness/{agents,skills}/`). Subagents run the same loop
  with their own context, one level deep, in parallel. Repo hooks (`post_tool`,
  `stop`) run in the sandbox.

## Sandbox and git

- One sandbox per session, from `infra/docker/sandbox.Dockerfile`: uid 1000,
  all capabilities dropped, no-new-privileges, CPU/memory limits, the
  workspace on a per-session volume. `SANDBOX_PROVIDER` picks the backend:
  `docker` (a local container) or `k8s` (a gVisor pod through GKE Agent Sandbox,
  driven over the Kubernetes exec API).
- Network modes per project: `none`, `full`, and `allowlist` (default), whose
  only exit is the egress proxy (Squid with the domain allowlist in
  `infra/helm/agentharness/files/egress`). Docker enforces them with networks,
  the cluster with the NetworkPolicies in `infra/helm/agentharness-sandbox`:
  sandboxes can't reach Postgres, Redis or the metadata server in any mode. In
  the cluster `none` still reaches the API's git proxy, so the repo can be cloned.
- The sandbox's git remote is the API's `/git/{session}.git`, authenticated by a
  session-scoped token. The proxy adds the real installation token and refuses
  pushes to any ref but the session branch. The runner fetches and merges before
  each run and push, commits leftovers when a run ends, and never force-pushes.
- In the cluster only the runner's ServiceAccount may manage sandboxes, and only
  in the sandbox namespace. Sandbox pods have no token and no permissions.
- Cleanup: a sandbox idle for 30 minutes is stopped; one idle for 7 days is
  deleted with its volume (the branch keeps the work).

## Desktop git sync

Uses the user's own `git` and credentials. Link a local clone whose `origin`
matches the project's repo; starting on a session switches the folder to
`agentharness/<session>` (clean tree required). Local commits on that branch
are pushed and the running agent merges them between steps; agent pushes are
fast-forwarded locally. Diverged history is rebased when clean, or handed to
the agent as a merge task. Uncommitted work is never sent silently.

## Guardrails

- `AUTH_ALLOWED_EMAILS`: only these emails can sign in (or refresh a session).
- `USER_SPEND_LIMIT_USD`: new messages are refused (HTTP 429) once a user's
  sessions active in the last 30 days cost this much.
- Per-run turn, cost and time limits (`RUN_MAX_TURNS`, `RUN_MAX_COST_USD`,
  `RUN_MAX_SECONDS`).
- `web_fetch`, MCP and A2A URLs go through one guard that blocks private
  addresses and re-checks every redirect.

## Deployment

Two images, `api` and `runner` (from `infra/docker/python.Dockerfile`), plus
`sandbox`. The `agentharness` chart runs the API (several replicas, behind a GKE
Ingress), the runners and a pre-upgrade migration Job; `agentharness-data` runs
Postgres (CloudNativePG, with backups) and Redis. Pushes to `main` deploy to
dev; a published release promotes the same images to prod. See
[`infra/gcp/README.md`](../infra/gcp/README.md).
