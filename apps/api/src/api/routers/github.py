"""
/github — connect the GitHub App and pick repositories.

  GET    /github/status                  is the App configured; installations
  POST   /github/connect                 a URL to open in the browser: install the
                                         App (or change which repos it can see)
  POST   /github/authorize               a URL that only re-runs user authorization,
                                         to pick up installations made elsewhere
  GET    /github/callback                GitHub redirects here (no bearer token)
  GET    /github/repos                   repos across my installations
  DELETE /github/installations/{id}      forget an installation

The callback is unauthenticated: `state` (a short-lived signed token) says who
started the flow, and `installation_id` in the redirect can be forged, so the
callback exchanges `code` for a user token and keeps only installations GitHub
says that user can access.
"""

from __future__ import annotations

import html
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from github_app import GitHubApp, GitHubError
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.deps import get_current_user
from api.models import GitHubInstallation, User
from api.services.github import get_github, require_github
from api.services.tokens import InvalidTokenError, create_github_state, decode_github_state

logger = logging.getLogger(__name__)
router = APIRouter()


class InstallationRead(BaseModel):
    installation_id: int
    account_login: str
    account_type: str


class GitHubStatus(BaseModel):
    configured: bool
    installations: list[InstallationRead]


class ConnectUrl(BaseModel):
    url: str


class RepoRead(BaseModel):
    full_name: str
    default_branch: str
    private: bool
    installation_id: int
    html_url: str | None = None


async def _installations(db: AsyncSession, user: User) -> list[GitHubInstallation]:
    result = await db.execute(
        select(GitHubInstallation)
        .where(GitHubInstallation.user_id == user.id)
        .order_by(GitHubInstallation.account_login)
    )
    return list(result.scalars())


def _read(row: GitHubInstallation) -> InstallationRead:
    return InstallationRead(
        installation_id=row.installation_id,
        account_login=row.account_login,
        account_type=row.account_type,
    )


@router.get("/status", response_model=GitHubStatus)
async def github_status(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> GitHubStatus:
    return GitHubStatus(
        configured=get_github().configured,
        installations=[_read(r) for r in await _installations(db, user)],
    )


@router.post("/connect", response_model=ConnectUrl)
async def connect(
    user: User = Depends(get_current_user), github: GitHubApp = Depends(require_github)
) -> ConnectUrl:
    if not github.config.slug:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "GITHUB_APP_SLUG is not set.")
    return ConnectUrl(url=github.install_url(create_github_state(user.id)))


@router.post("/authorize", response_model=ConnectUrl)
async def authorize(
    user: User = Depends(get_current_user), github: GitHubApp = Depends(require_github)
) -> ConnectUrl:
    if not github.config.client_id:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "GITHUB_CLIENT_ID is not set.")
    query = urlencode({"client_id": github.config.client_id,
                       "state": create_github_state(user.id)})
    return ConnectUrl(url=f"{github.config.web_url}/login/oauth/authorize?{query}")


def _page(title: str, body: str, *, ok: bool) -> HTMLResponse:
    color = "#4ade80" if ok else "#f87171"
    return HTMLResponse(
        f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,sans-serif;background:#111;color:#ddd;display:flex;
height:100vh;align-items:center;justify-content:center;margin:0}}
main{{max-width:460px;text-align:center}}h1{{color:{color};font-size:20px}}</style></head>
<body><main><h1>{html.escape(title)}</h1><p>{html.escape(body)}</p></main></body></html>""",
        status_code=200 if ok else 400,
    )


@router.get("/callback", response_class=HTMLResponse)
async def callback(
    state: str = Query(default=""),
    code: str = Query(default=""),
    installation_id: int | None = Query(default=None),
    setup_action: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> HTMLResponse:
    github = get_github()
    if setup_action == "request":
        return _page("Approval requested",
                     "An organization owner has to approve the installation. Connect again "
                     "once they have.", ok=True)
    try:
        user_id = decode_github_state(state)
    except InvalidTokenError:
        return _page("Link expired", "Start connecting GitHub again from AgentHarness.",
                     ok=False)
    user = await db.get(User, user_id)
    if user is None or not user.is_active or not github.configured:
        return _page("Can't connect", "This account or server can't connect GitHub.", ok=False)
    if not code:
        return _page("Authorization missing",
                     "Turn on “Request user authorization (OAuth) during installation” in the "
                     "GitHub App settings, then connect again.", ok=False)
    try:
        token = await github.exchange_user_code(code)
        accessible = await github.user_installations(token)
    except GitHubError as exc:
        logger.warning("GitHub callback failed: %s", exc)
        return _page("GitHub said no", str(exc), ok=False)

    ids = {int(i["id"]) for i in accessible}
    if installation_id is not None and installation_id not in ids:
        return _page("Not your installation",
                     "Your GitHub account can't access that installation.", ok=False)

    existing = {r.installation_id: r for r in await _installations(db, user)}
    for item in accessible:
        account = item.get("account") or {}
        row = existing.get(int(item["id"]))
        if row is None:
            db.add(GitHubInstallation(
                user_id=user.id,
                installation_id=int(item["id"]),
                account_login=str(account.get("login") or "?"),
                account_type=str(account.get("type") or "User"),
            ))
        else:
            row.account_login = str(account.get("login") or row.account_login)
    # Installations the user can no longer access are dropped.
    gone = set(existing) - ids
    if gone:
        await db.execute(delete(GitHubInstallation).where(
            GitHubInstallation.user_id == user.id,
            GitHubInstallation.installation_id.in_(gone),
        ))
    await db.commit()
    return _page("GitHub connected", "You can close this tab and go back to AgentHarness.",
                 ok=True)


@router.get("/repos", response_model=list[RepoRead])
async def repos(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    github: GitHubApp = Depends(require_github),
) -> list[RepoRead]:
    out: list[RepoRead] = []
    for row in await _installations(db, user):
        try:
            items = await github.installation_repos(row.installation_id)
        except GitHubError as exc:
            logger.warning("repos of installation %s: %s", row.installation_id, exc)
            continue
        out.extend(
            RepoRead(
                full_name=str(r["full_name"]),
                default_branch=str(r.get("default_branch") or "main"),
                private=bool(r.get("private")),
                installation_id=row.installation_id,
                html_url=r.get("html_url"),
            )
            for r in items
        )
    return sorted(out, key=lambda r: r.full_name.lower())


@router.delete("/installations/{installation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def forget_installation(
    installation_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    await db.execute(delete(GitHubInstallation).where(
        GitHubInstallation.user_id == user.id,
        GitHubInstallation.installation_id == installation_id,
    ))
    await db.commit()
