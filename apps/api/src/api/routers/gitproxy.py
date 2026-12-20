"""
/git/{session}.git — a git smart-HTTP proxy in front of GitHub.

The sandbox's `origin` points here, with a session-scoped token (store.gittoken)
as the HTTP Basic password. The proxy:

  * checks the token names this session and hasn't expired
  * forwards to https://github.com/<repo>.git with the App installation token,
    which therefore never enters the sandbox
  * lets fetches through (any branch: the agent may merge `<branch>-local`)
  * rejects any push that updates a ref other than the session's branch, or
    deletes it

  GET  /git/{session}.git/info/refs?service=git-upload-pack|git-receive-pack
  POST /git/{session}.git/git-upload-pack
  POST /git/{session}.git/git-receive-pack
"""

from __future__ import annotations

import base64
import gzip
import logging
import uuid
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response, StreamingResponse
from github_app import GitHubError
from sqlalchemy.ext.asyncio import AsyncSession
from store import InvalidGitToken, verify_git_token

from api.config import get_settings
from api.db.session import get_db
from api.models import AgentSession, Project
from api.services.github import get_github

logger = logging.getLogger(__name__)
router = APIRouter()

SERVICES = ("git-upload-pack", "git-receive-pack")
ZERO_OID = "0" * 40
_FORWARD = ("content-type", "accept", "git-protocol", "user-agent", "content-encoding")


class PushRejected(Exception):
    pass


def _unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Authentication required",
        headers={"WWW-Authenticate": 'Basic realm="AgentHarness"'},
    )


def _session_id(repo_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(repo_name.removesuffix(".git"))
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found") from exc


def _token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value:
        raise _unauthorized()
    try:
        _, _, password = base64.b64decode(value).decode().partition(":")
    except ValueError as exc:
        raise _unauthorized() from exc
    return password


async def _target(
    repo_name: str, request: Request, db: AsyncSession
) -> tuple[AgentSession, Project]:
    session_id = _session_id(repo_name)
    try:
        token = verify_git_token(get_settings().secret_key, _token(request))
    except InvalidGitToken as exc:
        raise _unauthorized() from exc
    if token.session_id != session_id:
        raise _unauthorized()
    session = await db.get(AgentSession, session_id)
    project = await db.get(Project, session.project_id) if session else None
    if session is None or project is None or not project.repo or not session.work_branch:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if project.installation_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The project has no GitHub access")
    return session, project


def parse_push_commands(body: bytes) -> list[tuple[str, str, str]]:
    """The (old, new, ref) updates at the start of a receive-pack request.

    pkt-line framing: 4 hex digits of length (including themselves), then the
    data; "0000" ends the command list. The first command carries
    capabilities after a NUL. A shallow client may send "shallow <oid>" first.
    """
    commands: list[tuple[str, str, str]] = []
    pos = 0
    while pos + 4 <= len(body):
        try:
            length = int(body[pos : pos + 4], 16)
        except ValueError as exc:
            raise PushRejected("malformed push request") from exc
        if length == 0:
            return commands
        if length < 4 or pos + length > len(body):
            raise PushRejected("malformed push request")
        line = body[pos + 4 : pos + length].split(b"\0", 1)[0].decode("utf-8", "replace")
        pos += length
        line = line.rstrip("\n")
        if line.startswith("shallow "):
            continue
        parts = line.split(" ")
        if len(parts) != 3:
            raise PushRejected("malformed push command")
        commands.append((parts[0], parts[1], parts[2]))
    raise PushRejected("push request ended early")


def check_push(commands: list[tuple[str, str, str]], branch: str) -> None:
    allowed = f"refs/heads/{branch}"
    if not commands:
        raise PushRejected("empty push")
    for _old, new, ref in commands:
        if ref != allowed:
            raise PushRejected(f"this session may only push {allowed}, not {ref}")
        if new == ZERO_OID:
            raise PushRejected(f"deleting {allowed} is not allowed")


async def _upstream(
    method: str,
    url: str,
    request: Request,
    installation_id: int,
    body: bytes | None = None,
    *,
    drop_encoding: bool = False,
) -> StreamingResponse:
    try:
        token = await get_github().installation_token(installation_id)
    except GitHubError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"GitHub: {exc}") from exc
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    headers = {k: v for k, v in request.headers.items() if k.lower() in _FORWARD}
    if drop_encoding:
        headers.pop("content-encoding", None)
        headers.pop("Content-Encoding", None)
    headers["Authorization"] = f"Basic {auth}"

    client = httpx.AsyncClient(timeout=httpx.Timeout(30, read=600))
    upstream = await client.send(
        client.build_request(method, url, headers=headers, content=body), stream=True
    )

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    passthrough = {
        k: v for k, v in upstream.headers.items()
        if k.lower() in ("content-type", "content-encoding", "cache-control")
    }
    return StreamingResponse(relay(), status_code=upstream.status_code, headers=passthrough)


@router.get("/{repo_name}/info/refs")
async def info_refs(
    repo_name: str, request: Request, service: str = "", db: AsyncSession = Depends(get_db)
) -> Response:
    if service not in SERVICES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only smart HTTP is supported")
    _, project = await _target(repo_name, request, db)
    assert project.installation_id is not None
    url = f"{get_github().git_url(str(project.repo))}/info/refs?service={service}"
    return await _upstream("GET", url, request, project.installation_id)


@router.post("/{repo_name}/git-upload-pack")
async def upload_pack(
    repo_name: str, request: Request, db: AsyncSession = Depends(get_db)
) -> Response:
    _, project = await _target(repo_name, request, db)
    assert project.installation_id is not None
    body = await request.body()
    url = f"{get_github().git_url(str(project.repo))}/git-upload-pack"
    return await _upstream("POST", url, request, project.installation_id, body)


@router.post("/{repo_name}/git-receive-pack")
async def receive_pack(
    repo_name: str, request: Request, db: AsyncSession = Depends(get_db)
) -> Response:
    session, project = await _target(repo_name, request, db)
    assert project.installation_id is not None and session.work_branch is not None
    limit = get_settings().git_proxy_max_push_bytes
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Push too large")
    body = bytes(raw)
    gzipped = request.headers.get("content-encoding", "").lower() == "gzip"
    if gzipped:
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad gzip body") from exc
    try:
        check_push(parse_push_commands(body), session.work_branch)
    except PushRejected as exc:
        logger.warning("git proxy: rejected push for session %s: %s", session.id, exc)
        return Response(f"Push rejected: {exc}\n", status_code=403, media_type="text/plain")
    url = f"{get_github().git_url(str(project.repo))}/git-receive-pack"
    return await _upstream(
        "POST", url, request, project.installation_id, body, drop_encoding=gzipped
    )
