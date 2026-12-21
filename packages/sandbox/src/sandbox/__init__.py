"""agentharness-sandbox: the SandboxProvider protocol and its backends.

  base     Sandbox (exec, read, write, background jobs), SandboxProvider
  memory   in-memory sandbox for tests
  docker   one hardened container + volume per session (needs Docker)
  k8s      one gVisor pod + volume per session (GKE Agent Sandbox)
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


def make_provider(name: str, **options: object) -> SandboxProvider | None:
    """The provider named by SANDBOX_PROVIDER: none, docker, k8s or memory.

    ``options`` are the fields of that backend's config class.
    """
    name = (name or "none").strip().lower()
    if name == "none":
        return None
    if name == "memory":
        return MemoryProvider()
    if name == "docker":
        from sandbox.docker import DockerConfig, DockerProvider

        return DockerProvider(DockerConfig(**options))  # type: ignore[arg-type]
    if name == "k8s":
        from sandbox.k8s import K8sConfig, K8sProvider

        return K8sProvider(K8sConfig(**options))  # type: ignore[arg-type]
    raise ValueError(f"unknown SANDBOX_PROVIDER {name!r} (none, docker, k8s, memory)")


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
