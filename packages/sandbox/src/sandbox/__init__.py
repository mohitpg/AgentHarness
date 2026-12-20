"""agentharness-sandbox: the SandboxProvider protocol and its backends.

  base     Sandbox (exec, read, write, background jobs), SandboxProvider
  memory   in-memory sandbox for tests
  docker   one hardened container + volume per session (needs Docker)
"""

from sandbox.base import (
    WORKDIR,
    BackgroundJob,
    ExecResult,
    Sandbox,
    SandboxError,
    SandboxProvider,
    SandboxSpec,
    SandboxUnavailable,
    resolve_path,
)
from sandbox.memory import MemoryProvider, MemorySandbox


def make_provider(name: str, **docker_options: object) -> SandboxProvider | None:
    """The provider named by SANDBOX_PROVIDER: none, docker or memory."""
    name = (name or "none").strip().lower()
    if name == "none":
        return None
    if name == "memory":
        return MemoryProvider()
    if name == "docker":
        from sandbox.docker import DockerConfig, DockerProvider

        return DockerProvider(DockerConfig(**docker_options))  # type: ignore[arg-type]
    raise ValueError(f"unknown SANDBOX_PROVIDER {name!r} (none, docker, memory)")


__all__ = [
    "WORKDIR",
    "BackgroundJob",
    "ExecResult",
    "MemoryProvider",
    "MemorySandbox",
    "Sandbox",
    "SandboxError",
    "SandboxProvider",
    "SandboxSpec",
    "SandboxUnavailable",
    "make_provider",
    "resolve_path",
]
