# syntax=docker/dockerfile:1
#
# The per-session sandbox: the agent's shell, file tools and tests run here.
# Build from the repo root:
#
#   docker build -f infra/docker/sandbox.Dockerfile -t agentharness-sandbox .
#
# The runner starts one container per session (packages/sandbox, DockerProvider)
# as uid 1000 with all capabilities dropped, and mounts the session's volume at
# /workspace. No credentials are baked in or passed in: git talks to the API's
# git proxy with a session-scoped token.

FROM debian:bookworm-slim

ARG NODE_MAJOR=22

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_LINK_MODE=copy

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git gnupg less openssh-client procps \
        ripgrep jq unzip xz-utils patch file \
        build-essential pkg-config \
 && curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && rm -rf /var/lib/apt/lists/*

# uv, and Python 3.12 managed by uv (also on PATH as python / python3).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/
RUN uv python install 3.12 \
 && ln -sf "$(uv python find 3.12)" /usr/local/bin/python3 \
 && ln -sf /usr/local/bin/python3 /usr/local/bin/python \
 && chmod -R a+rX "$UV_PYTHON_INSTALL_DIR"

RUN groupadd --gid 1000 agent \
 && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash agent \
 && install -d -o 1000 -g 1000 /workspace

USER 1000:1000
ENV HOME=/home/agent \
    PATH=/home/agent/.local/bin:$PATH \
    GIT_TERMINAL_PROMPT=0
RUN git config --global init.defaultBranch main \
 && git config --global user.name "AgentHarness" \
 && git config --global user.email "agent@agentharness.local" \
 && git config --global --add safe.directory /workspace

WORKDIR /workspace
CMD ["sleep", "infinity"]
