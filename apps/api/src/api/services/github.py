"""The process-wide GitHub App client, built from the API settings."""

from __future__ import annotations

from functools import lru_cache

from fastapi import HTTPException, status
from github_app import GitHubApp, GitHubConfig, load_private_key

from api.config import get_settings


@lru_cache
def get_github() -> GitHubApp:
    s = get_settings()
    return GitHubApp(
        GitHubConfig(
            app_id=s.github_app_id,
            slug=s.github_app_slug,
            client_id=s.github_client_id,
            client_secret=s.github_client_secret,
            private_key=load_private_key(s.github_app_private_key, s.github_app_private_key_path),
        )
    )


def require_github() -> GitHubApp:
    """FastAPI dependency: the client, or 503 when the App isn't configured."""
    github = get_github()
    if not github.configured:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GitHub isn't set up on this server (GITHUB_APP_ID and the private key).",
        )
    return github
