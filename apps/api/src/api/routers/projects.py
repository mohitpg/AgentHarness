"""
/projects — the signed-in user's projects (the isolation boundary for user data).

  GET    /projects         list my projects (oldest first)
  POST   /projects         create one
  PATCH  /projects/{id}    rename; link a GitHub repo; instructions, setup
                           script, sandbox network mode, permission rules
  DELETE /projects/{id}    delete it and everything in it (not the last one)

The desktop sends the active project as `X-Project-Id` on every data request;
see `api.deps.get_scope`.
"""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from github_app import GitHubError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.deps import get_current_user, owned_project
from api.models import Attachment, GitHubInstallation, Project, User
from api.schemas.projects import ProjectCreate, ProjectRead, ProjectUpdate
from api.services.github import get_github
from api.services.staging import remove_files

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

router = APIRouter()


async def _get_owned(db: AsyncSession, user: User, project_id: uuid.UUID) -> Project:
    project = await owned_project(db, user.id, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


@router.get("", response_model=list[ProjectRead])
async def list_projects(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> list[Project]:
    result = await db.execute(
        select(Project).where(Project.owner_id == user.id).order_by(Project.created_at)
    )
    return list(result.scalars().all())


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Project:
    project = Project(owner_id=user.id, name=payload.name.strip())
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return project


@router.patch("/{project_id}", response_model=ProjectRead)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Project:
    project = await _get_owned(db, user, project_id)
    fields = payload.model_fields_set
    if payload.name is not None:
        project.name = payload.name.strip()
    if "repo" in fields:
        await _link_repo(db, user, project, payload)
    elif payload.default_branch is not None and project.repo:
        project.default_branch = payload.default_branch.strip() or project.default_branch
    if "instructions" in fields:
        project.instructions = (payload.instructions or "").strip() or None
    if "setup_script" in fields:
        project.setup_script = (payload.setup_script or "").strip() or None
    if payload.network_mode is not None:
        project.network_mode = payload.network_mode
    if payload.permission_rules is not None:
        project.permission_rules = [
            r.model_dump(exclude_none=True) for r in payload.permission_rules
        ]
    await db.commit()
    await db.refresh(project)
    return project


async def _link_repo(
    db: AsyncSession, user: User, project: Project, payload: ProjectUpdate
) -> None:
    """Point the project at a repo one of my GitHub installations can access."""
    repo = (payload.repo or "").strip().removeprefix("https://github.com/").removesuffix(".git")
    if not repo:
        project.repo = project.default_branch = project.installation_id = None
        return
    if not _REPO_RE.match(repo):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "repo must be owner/name")
    github = get_github()
    if not github.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "GitHub isn't set up here.")
    query = select(GitHubInstallation.installation_id).where(
        GitHubInstallation.user_id == user.id
    )
    if payload.installation_id is not None:
        query = query.where(GitHubInstallation.installation_id == payload.installation_id)
    candidates = list((await db.execute(query)).scalars())
    if not candidates:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connect GitHub first.")
    for installation_id in candidates:
        try:
            info = await github.repo(installation_id, repo)
        except GitHubError:
            continue
        project.repo = str(info.get("full_name") or repo)
        project.installation_id = installation_id
        project.default_branch = (
            (payload.default_branch or "").strip() or str(info.get("default_branch") or "main")
        )
        return
    raise HTTPException(
        status.HTTP_404_NOT_FOUND,
        f"None of your GitHub installations can access {repo}.",
    )


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    project = await _get_owned(db, user, project_id)
    count = await db.scalar(
        select(func.count()).select_from(Project).where(Project.owner_id == user.id)
    )
    if count <= 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "Can't delete your only project")

    # Rows cascade with the project (sessions, events, runs, documents); the
    # staged attachment files on disk don't, so sweep them. A runner working on
    # one of its runs stops at its next append (the run row is gone).
    paths = (
        await db.execute(
            select(Attachment.path).where(
                Attachment.project_id == project_id, Attachment.user_id == user.id
            )
        )
    ).scalars().all()
    await db.delete(project)
    await db.commit()
    remove_files(paths)
