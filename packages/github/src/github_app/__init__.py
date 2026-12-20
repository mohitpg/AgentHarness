"""
agentharness-github: a small GitHub App client shared by the API and the runner.

  app JWT              RS256, signed with the App's private key (10 min max)
  installation tokens  minted per installation, cached until shortly before expiry
  user authorization   the install callback's `code`, exchanged for a user token,
                       used only to check which installations the user can access
  REST calls           repos, compare, pull requests

Installation tokens never leave the API and runner processes; the sandbox only
ever sees a session-scoped token for the API's git proxy.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt

API_URL = "https://api.github.com"
WEB_URL = "https://github.com"
_ACCEPT = "application/vnd.github+json"
_VERSION = "2022-11-28"


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def load_private_key(value: str = "", path: str = "") -> str:
    """The PEM from GITHUB_APP_PRIVATE_KEY (with literal \\n allowed) or a file."""
    if value.strip():
        return value.replace("\\n", "\n").strip() + "\n"
    if path.strip():
        return Path(path).read_text(encoding="utf-8")
    return ""


@dataclass(frozen=True)
class GitHubConfig:
    app_id: str = ""
    private_key: str = ""
    client_id: str = ""
    client_secret: str = ""
    slug: str = ""
    api_url: str = API_URL
    web_url: str = WEB_URL

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.private_key)


class GitHubApp:
    def __init__(self, config: GitHubConfig, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client
        self._tokens: dict[int, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return self.config.configured

    # ── auth ──────────────────────────────────────────────────────────────────
    def app_jwt(self) -> str:
        if not self.configured:
            raise GitHubError("The GitHub App is not configured (GITHUB_APP_ID / private key).")
        now = int(time.time())
        claims = {"iat": now - 60, "exp": now + 540, "iss": str(self.config.app_id)}
        return jwt.encode(claims, self.config.private_key, algorithm="RS256")

    async def installation_token(self, installation_id: int) -> str:
        async with self._lock:
            cached = self._tokens.get(installation_id)
            if cached and cached[1] - time.time() > 300:
                return cached[0]
            data = await self._request(
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                bearer=self.app_jwt(),
            )
            token = str(data["token"])
            expires = _parse_time(str(data.get("expires_at") or "")) or time.time() + 3000
            self._tokens[installation_id] = (token, expires)
            return token

    def install_url(self, state: str) -> str:
        return (
            f"{self.config.web_url}/apps/{self.config.slug}/installations/new?"
            + urlencode({"state": state})
        )

    def git_url(self, repo: str) -> str:
        return f"{self.config.web_url}/{repo}.git"

    async def exchange_user_code(self, code: str) -> str:
        """Exchange the callback's `code` for a user access token."""
        client = self._client or httpx.AsyncClient(timeout=20)
        try:
            resp = await client.post(
                f"{self.config.web_url}/login/oauth/access_token",
                data={
                    "client_id": self.config.client_id,
                    "client_secret": self.config.client_secret,
                    "code": code,
                },
                headers={"Accept": "application/json"},
            )
        finally:
            if self._client is None:
                await client.aclose()
        data = resp.json() if resp.content else {}
        token = data.get("access_token")
        if resp.status_code != 200 or not token:
            raise GitHubError(
                str(data.get("error_description") or data.get("error") or "code exchange failed"),
                resp.status_code,
            )
        return str(token)

    # ── REST ──────────────────────────────────────────────────────────────────
    async def user_installations(self, user_token: str) -> list[dict[str, Any]]:
        data = await self._request("GET", "/user/installations?per_page=100", bearer=user_token)
        return list(data.get("installations") or [])

    async def installation(self, installation_id: int) -> dict[str, Any]:
        return await self._request(
            "GET", f"/app/installations/{installation_id}", bearer=self.app_jwt()
        )

    async def installation_repos(self, installation_id: int) -> list[dict[str, Any]]:
        token = await self.installation_token(installation_id)
        repos: list[dict[str, Any]] = []
        for page in range(1, 11):  # up to 1,000 repos
            data = await self._request(
                "GET", f"/installation/repositories?per_page=100&page={page}", bearer=token
            )
            batch = list(data.get("repositories") or [])
            repos.extend(batch)
            if len(batch) < 100:
                break
        return repos

    async def repo(self, installation_id: int, repo: str) -> dict[str, Any]:
        token = await self.installation_token(installation_id)
        return await self._request("GET", f"/repos/{repo}", bearer=token)

    async def compare(
        self, installation_id: int, repo: str, base: str, head: str
    ) -> dict[str, Any]:
        token = await self.installation_token(installation_id)
        spec = f"{quote(base, safe='')}...{quote(head, safe='')}"
        return await self._request("GET", f"/repos/{repo}/compare/{spec}", bearer=token)

    async def find_pull_request(
        self, installation_id: int, repo: str, head: str
    ) -> dict[str, Any] | None:
        token = await self.installation_token(installation_id)
        owner = repo.split("/", 1)[0]
        pulls = await self._request(
            "GET",
            f"/repos/{repo}/pulls?state=open&head={quote(f'{owner}:{head}', safe=':')}",
            bearer=token,
        )
        items = pulls if isinstance(pulls, list) else []
        return items[0] if items else None

    async def create_pull_request(
        self,
        installation_id: int,
        repo: str,
        *,
        head: str,
        base: str,
        title: str,
        body: str = "",
        draft: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Open a PR, or return the open one for ``head``. (pr, created)."""
        token = await self.installation_token(installation_id)
        try:
            pr = await self._request(
                "POST",
                f"/repos/{repo}/pulls",
                bearer=token,
                json={"head": head, "base": base, "title": title, "body": body, "draft": draft},
            )
            return pr, True
        except GitHubError as exc:
            if exc.status != 422:
                raise
            existing = await self.find_pull_request(installation_id, repo, head)
            if existing is None:
                raise
            return existing, False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        bearer: str,
        json: dict[str, Any] | None = None,
    ) -> Any:
        client = self._client or httpx.AsyncClient(timeout=30)
        try:
            resp = await client.request(
                method,
                f"{self.config.api_url}{path}",
                json=json,
                headers={
                    "Authorization": f"Bearer {bearer}",
                    "Accept": _ACCEPT,
                    "X-GitHub-Api-Version": _VERSION,
                },
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc
        finally:
            if self._client is None:
                await client.aclose()
        if resp.status_code >= 400:
            try:
                message = str(resp.json().get("message") or resp.text)
            except ValueError:
                message = resp.text
            raise GitHubError(f"GitHub {resp.status_code}: {message}", resp.status_code)
        return resp.json() if resp.content else {}


def _parse_time(value: str) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


__all__ = ["API_URL", "WEB_URL", "GitHubApp", "GitHubConfig", "GitHubError", "load_private_key"]
