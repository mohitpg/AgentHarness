"""
The Docker backend: one container plus one named volume per session.

The `docker` SDK is synchronous, so every call runs in a worker thread; that
works with any asyncio event loop, including the selector loop the runner uses
on Windows.

Hardening on every container: a non-root user (uid 1000), all Linux
capabilities dropped, `no-new-privileges`, and CPU, memory and pid limits. The
workspace lives on the volume `agentharness-ws-<session>`, so a container that
is removed or crashes comes back with the clone intact. Pausing is
`docker stop`; resuming starts it again.

Network: `none` gets no network at all. `full` attaches to `network` (default
`bridge`) and reaches the API's git proxy through `host.docker.internal`.
`allowlist` attaches to `allowlist_network`, an internal Docker network whose
only way out is the egress proxy at `proxy_url` (a domain allowlist, see
infra/helm/agentharness/files/egress). All HTTP(S), git to the API included, goes through it, so a
domain that isn't listed fails from inside the sandbox.
"""

from __future__ import annotations

import asyncio
import io
import logging
import posixpath
import tarfile
from dataclasses import dataclass, field
from typing import Any

from sandbox.base import (
    MAX_READ_BYTES,
    ExecResult,
    Sandbox,
    SandboxError,
    SandboxSpec,
    SandboxUnavailable,
    resolve_path,
)

logger = logging.getLogger(__name__)

USER = "1000:1000"
LABEL = "agentharness.sandbox"


@dataclass
class DockerConfig:
    image: str = "agentharness-sandbox:latest"
    cpus: float = 2.0
    memory: str = "4g"
    pids: int = 512
    network: str = "bridge"
    # network_mode=allowlist: internal network + egress proxy (both or neither).
    allowlist_network: str = ""
    proxy_url: str = ""
    # host.docker.internal → the host, so the sandbox can reach the API's git
    # proxy (Docker Desktop resolves it already; Linux needs host-gateway).
    extra_hosts: dict[str, str] = field(
        default_factory=lambda: {"host.docker.internal": "host-gateway"}
    )


def _names(session_id: str) -> tuple[str, str]:
    return f"agentharness-sb-{session_id}", f"agentharness-ws-{session_id}"


class DockerSandbox(Sandbox):
    def __init__(self, container: Any) -> None:
        self._container = container
        self.id = str(container.name)

    async def _exec(
        self, argv: list[str], *, cwd: str, env: dict[str, str] | None
    ) -> ExecResult:
        def run() -> ExecResult:
            code, (out, err) = self._container.exec_run(
                argv, user=USER, workdir=cwd, environment=env or {}, demux=True
            )
            return ExecResult(
                exit_code=int(code if code is not None else -1),
                stdout=(out or b"").decode("utf-8", "replace"),
                stderr=(err or b"").decode("utf-8", "replace"),
            )

        try:
            return await asyncio.to_thread(run)
        except Exception as exc:  # docker.errors.APIError, connection errors
            raise SandboxError(f"exec failed: {exc}") from exc

    async def read(self, path: str, *, max_bytes: int = MAX_READ_BYTES) -> bytes:
        full = resolve_path(path, self.workdir)

        def run() -> bytes:
            import docker.errors

            try:
                stream, stat = self._container.get_archive(full)
            except docker.errors.NotFound as exc:
                raise FileNotFoundError(full) from exc
            if stat.get("mode", 0) & 0x80000000:  # os.ModeDir in Go's FileMode
                raise IsADirectoryError(full)
            if int(stat.get("size", 0)) > max_bytes:
                raise ValueError(f"{full} is {stat['size']} bytes (limit {max_bytes})")
            buf = io.BytesIO(b"".join(stream))
            with tarfile.open(fileobj=buf) as tar:
                member = tar.next()
                if member is None or not member.isfile():
                    raise FileNotFoundError(full)
                extracted = tar.extractfile(member)
                return extracted.read() if extracted else b""

        return await asyncio.to_thread(run)

    async def write(self, path: str, data: bytes) -> None:
        full = resolve_path(path, self.workdir)
        parent, name = posixpath.split(full)
        mkdir = await self.exec(["mkdir", "-p", parent], timeout=30)
        if not mkdir.ok:
            raise SandboxError(f"mkdir {parent}: {mkdir.output.strip()}")

        def run() -> None:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                info.uid = info.gid = 1000
                tar.addfile(info, io.BytesIO(data))
            if not self._container.put_archive(parent, buf.getvalue()):
                raise SandboxError(f"could not write {full}")

        await asyncio.to_thread(run)


class DockerProvider:
    name = "docker"

    def __init__(self, config: DockerConfig | None = None) -> None:
        self.config = config or DockerConfig()
        self._client: Any = None

    def _docker(self) -> Any:
        if self._client is None:
            try:
                import docker

                self._client = docker.from_env()
                self._client.ping()
            except Exception as exc:
                self._client = None
                raise SandboxUnavailable(f"Docker is not reachable: {exc}") from exc
        return self._client

    async def create(self, spec: SandboxSpec) -> Sandbox:
        return DockerSandbox(await asyncio.to_thread(self._create, spec))

    def _create(self, spec: SandboxSpec) -> Any:
        import docker.errors

        client = self._docker()
        name, volume = _names(spec.session_id)
        try:  # a leftover container from a crash: replace it, keep the volume
            client.containers.get(name).remove(force=True)
        except docker.errors.NotFound:
            pass
        try:
            client.volumes.get(volume)
        except docker.errors.NotFound:
            client.volumes.create(volume, labels={LABEL: spec.session_id})

        env = dict(spec.env)
        cfg = self.config
        network: dict[str, Any]
        if spec.network_mode == "none":
            network = {"network_mode": "none"}
        elif spec.network_mode == "allowlist" and cfg.allowlist_network and cfg.proxy_url:
            # No route out but the proxy; git reaches the API through it too.
            network = {"network": cfg.allowlist_network}
            no_proxy = "localhost,127.0.0.1"
            env |= {
                "HTTP_PROXY": cfg.proxy_url, "HTTPS_PROXY": cfg.proxy_url,
                "http_proxy": cfg.proxy_url, "https_proxy": cfg.proxy_url,
                "NO_PROXY": no_proxy, "no_proxy": no_proxy,
            }
        else:
            network = {"network": cfg.network, "extra_hosts": cfg.extra_hosts}
        try:
            return client.containers.run(
                cfg.image,
                command=["sleep", "infinity"],
                name=name,
                detach=True,
                init=True,
                user=USER,
                working_dir="/workspace",
                volumes={volume: {"bind": "/workspace", "mode": "rw"}},
                environment=env,
                labels={LABEL: spec.session_id, **spec.labels},
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                mem_limit=cfg.memory,
                nano_cpus=int(cfg.cpus * 1_000_000_000),
                pids_limit=cfg.pids,
                **network,
            )
        except docker.errors.ImageNotFound as exc:
            raise SandboxUnavailable(
                f"Sandbox image {cfg.image!r} not found. Build it with "
                "`docker build -f infra/docker/sandbox.Dockerfile -t agentharness-sandbox .`"
            ) from exc
        except docker.errors.NotFound as exc:  # the network
            raise SandboxUnavailable(
                f"Sandbox network missing ({exc}). Start the egress proxy with "
                "`make infra-up`, or set SANDBOX_ALLOWLIST_NETWORK= to run without it."
            ) from exc

    async def resume(self, sandbox_id: str) -> Sandbox | None:
        def run() -> Any:
            import docker.errors

            try:
                container = self._docker().containers.get(sandbox_id)
            except docker.errors.NotFound:
                return None
            if container.status != "running":
                container.start()
                container.reload()
            return container

        container = await asyncio.to_thread(run)
        return DockerSandbox(container) if container is not None else None

    async def pause(self, sandbox_id: str) -> None:
        def run() -> None:
            import docker.errors

            try:
                self._docker().containers.get(sandbox_id).stop(timeout=10)
            except docker.errors.NotFound:
                pass

        await asyncio.to_thread(run)

    async def destroy(self, sandbox_id: str) -> None:
        def run() -> None:
            import docker.errors

            client = self._docker()
            try:
                container = client.containers.get(sandbox_id)
                session = container.labels.get(LABEL)
                container.remove(force=True)
            except docker.errors.NotFound:
                return
            if session:
                try:
                    client.volumes.get(_names(session)[1]).remove(force=True)
                except docker.errors.NotFound:
                    pass

        await asyncio.to_thread(run)
