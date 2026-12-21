"""
The Kubernetes backend: one Agent Sandbox per session, for GKE.

Each session gets a `Sandbox` resource (agents.x-k8s.io/v1beta1, installed by
infra/gcp/bootstrap.sh). Its controller runs one pod of the same name under
gVisor, plus a volume for /workspace that outlives the pod. Pausing sets
`operatingMode: Suspended`: the pod goes (and stops being billed), the volume
stays. Deleting the Sandbox deletes the volume with it.

Commands and files go through the pod's `exec` subresource, so the image needs
no daemon. Exec has no working directory or environment of its own, hence
`env -C`; and its stdin can't be closed, hence `head -c <n>` in `write`.

Network: the pod carries the label `agentharness.dev/network` and the
NetworkPolicies in infra/helm/agentharness-sandbox do the rest. `allowlist` can
only reach the egress proxy, `full` the internet and the API but nothing else
in the cluster, `none` only the API's git proxy.

The `kubernetes` client is synchronous, so calls run in worker threads. Each
call builds its own client: `kubernetes.stream` swaps a method on the client it
is given, which isn't thread-safe, and a new client re-reads the pod's rotating
service account token.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import posixpath
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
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

GROUP, VERSION, PLURAL = "agents.x-k8s.io", "v1beta1", "sandboxes"
NETWORK_LABEL = "agentharness.dev/network"
SESSION_LABEL = "agentharness.dev/session"
NETWORK_MODES = ("none", "allowlist", "full")
UID = 1000
CONTAINER = "sandbox"
VOLUME = "workspace"
# Longest silence on an exec connection before it counts as dead. Commands are
# bounded inside the pod by `timeout`, so this only catches a lost connection.
EXEC_SILENCE_SECONDS = 3700
STDIN_CHUNK = 256 * 1024
_STDIN, _STDOUT, _STDERR, _ERROR = 0, 1, 2, 3

# PID 1. Unlike `sleep infinity` it reaps finished background jobs (a zombie
# still looks alive to `kill -0`) and exits promptly on SIGTERM.
_INIT = "trap 'exit 0' TERM; while :; do sleep 3600 & wait $!; done"

_MISSING, _IS_DIR, _TOO_BIG = 44, 45, 46
_READ = (
    f'[ -e "$1" ] || exit {_MISSING}; [ -d "$1" ] && exit {_IS_DIR}; '
    f's=$(stat -Lc %s -- "$1") && [ "$s" -le "$2" ] || {{ echo "$s"; exit {_TOO_BIG}; }}; '
    'exec base64 -w0 -- "$1"'
)
_WRITE = (
    'set -o pipefail; mkdir -p -- "$(dirname -- "$1")" && '
    'head -c "$2" | base64 -d > "$1"'
)


@dataclass
class K8sConfig:
    image: str
    namespace: str
    cpus: float = 2.0
    memory: str = "4Gi"
    # Everything outside /workspace: /tmp, package caches, installed tools.
    ephemeral_storage: str = "5Gi"
    workspace_size: str = "10Gi"
    # Empty = the cluster's default runtime (e.g. a local kind cluster).
    runtime_class: str = "gvisor"
    service_account: str = "sandbox"
    # The egress proxy as the pod sees it (network_mode=allowlist).
    proxy_url: str = ""
    # A cold start can include adding a node and pulling the image.
    ready_timeout: float = 420.0
    poll_seconds: float = 2.0


def sandbox_name(session_id: str) -> str:
    return f"ah-{session_id}".lower()


def manifest(spec: SandboxSpec, cfg: K8sConfig) -> dict[str, Any]:
    """The Sandbox resource for a session."""
    # An unknown mode gets the tightest policy, never the loosest.
    mode = spec.network_mode if spec.network_mode in NETWORK_MODES else "none"
    env = dict(spec.env)
    if mode == "allowlist" and cfg.proxy_url:
        no_proxy = "localhost,127.0.0.1"
        env |= {
            "HTTP_PROXY": cfg.proxy_url, "HTTPS_PROXY": cfg.proxy_url,
            "http_proxy": cfg.proxy_url, "https_proxy": cfg.proxy_url,
            "NO_PROXY": no_proxy, "no_proxy": no_proxy,
        }
    labels = {**spec.labels, SESSION_LABEL: spec.session_id, NETWORK_LABEL: mode}
    size = {
        "cpu": f"{cfg.cpus:g}",
        "memory": cfg.memory,
        "ephemeral-storage": cfg.ephemeral_storage,
    }
    pod: dict[str, Any] = {
        "serviceAccountName": cfg.service_account,
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "terminationGracePeriodSeconds": 5,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": UID,
            "runAsGroup": UID,
            "fsGroup": UID,
            "fsGroupChangePolicy": "OnRootMismatch",
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [
            {
                "name": CONTAINER,
                "image": cfg.image,
                "command": ["bash", "-c", _INIT],
                "env": [{"name": k, "value": v} for k, v in env.items()],
                "resources": {"requests": size, "limits": size},
                "securityContext": {
                    "allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"]},
                },
                # A subPath, so the disk's root-owned lost+found stays out of the repo.
                "volumeMounts": [
                    {"name": VOLUME, "mountPath": "/workspace", "subPath": "workspace"}
                ],
            }
        ],
    }
    if cfg.runtime_class:
        pod["runtimeClassName"] = cfg.runtime_class
    if cfg.runtime_class == "gvisor":  # GKE's gVisor nodes
        pod["nodeSelector"] = {"sandbox.gke.io/runtime": "gvisor"}
        pod["tolerations"] = [
            {
                "key": "sandbox.gke.io/runtime",
                "operator": "Equal",
                "value": "gvisor",
                "effect": "NoSchedule",
            }
        ]
    return {
        "apiVersion": f"{GROUP}/{VERSION}",
        "kind": "Sandbox",
        "metadata": {"name": sandbox_name(spec.session_id), "labels": labels},
        "spec": {
            "operatingMode": "Running",
            "podTemplate": {
                "metadata": {
                    "labels": labels,
                    # Don't let the autoscaler move a pod that is mid-run.
                    "annotations": {"cluster-autoscaler.kubernetes.io/safe-to-evict": "false"},
                },
                "spec": pod,
            },
            "volumeClaimTemplates": [
                {
                    "metadata": {"name": VOLUME},
                    "spec": {
                        "accessModes": ["ReadWriteOnce"],
                        "resources": {"requests": {"storage": cfg.workspace_size}},
                    },
                }
            ],
        },
    }


# ── The Kubernetes API (synchronous; tests replace it with a fake) ───────────


class Conflict(Exception):
    """A Sandbox with this name already exists."""


def parse_exit_code(status: bytes) -> int:
    """The exit code from an exec's error channel (a JSON `Status`)."""
    try:
        data = json.loads(status)
    except ValueError as exc:
        raise SandboxError("the connection closed before the command finished") from exc
    if data.get("status") == "Success":
        return 0
    for cause in (data.get("details") or {}).get("causes") or []:
        if cause.get("reason") == "ExitCode":
            return int(cause["message"])
    raise SandboxError(data.get("message") or "exec failed")


def read_channels(ws: Any) -> dict[int, bytes]:
    """Read an exec websocket to its end; output per channel.

    Not `WSClient.run_forever`: it polls the raw socket, so it misses frames
    already buffered by TLS and can wait for data that has arrived.
    """
    from websocket import ABNF, WebSocketConnectionClosedException

    chunks: dict[int, list[bytes]] = defaultdict(list)
    while True:
        try:
            opcode, frame = ws.recv_data_frame(True)
        except WebSocketConnectionClosedException:
            break  # a missing exit status makes this an error in parse_exit_code
        if opcode == ABNF.OPCODE_CLOSE:
            break
        if opcode in (ABNF.OPCODE_BINARY, ABNF.OPCODE_TEXT) and len(frame.data) > 1:
            chunks[frame.data[0]].append(bytes(frame.data[1:]))
    return {channel: b"".join(parts) for channel, parts in chunks.items()}


class K8sApi:
    def __init__(self, namespace: str) -> None:
        self.namespace = namespace

    def _client(self) -> Any:
        from kubernetes import client, config

        cfg = client.Configuration()
        try:
            config.load_incluster_config(client_configuration=cfg)
        except config.ConfigException:
            try:
                config.load_kube_config(client_configuration=cfg)
            except Exception as exc:
                raise SandboxUnavailable(f"no Kubernetes credentials: {exc}") from exc
        return client.ApiClient(cfg)

    @contextlib.contextmanager
    def _call(self, what: str) -> Iterator[Any]:
        """A client for one call; API errors become SandboxErrors."""
        from kubernetes.client.rest import ApiException

        with self._client() as api:
            try:
                yield api
            except ApiException as exc:
                if exc.status in (404, 409):
                    raise
                raise SandboxError(f"{what}: {exc.status} {exc.reason}: {exc.body}") from exc
            except SandboxError:
                raise
            except Exception as exc:  # connection errors
                raise SandboxError(f"{what}: {exc}") from exc

    def get_sandbox(self, name: str) -> dict[str, Any] | None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        try:
            with self._call("get sandbox") as api:
                found: dict[str, Any] = client.CustomObjectsApi(api).get_namespaced_custom_object(
                    GROUP, VERSION, self.namespace, PLURAL, name
                )
                return found
        except ApiException:
            return None

    def create_sandbox(self, body: dict[str, Any]) -> None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        try:
            with self._call("create sandbox") as api:
                client.CustomObjectsApi(api).create_namespaced_custom_object(
                    GROUP, VERSION, self.namespace, PLURAL, body
                )
        except ApiException as exc:
            if exc.status == 409:
                raise Conflict(body["metadata"]["name"]) from exc
            raise SandboxUnavailable(
                f"Agent Sandbox isn't installed, or namespace {self.namespace!r} doesn't exist "
                "(run the `sandbox` step of infra/gcp/bootstrap.sh)"
            ) from exc

    def set_operating_mode(self, name: str, mode: str) -> bool:
        """False if the sandbox is gone."""
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        try:
            with self._call("update sandbox") as api:
                client.CustomObjectsApi(api).patch_namespaced_custom_object(
                    GROUP, VERSION, self.namespace, PLURAL, name,
                    [{"op": "add", "path": "/spec/operatingMode", "value": mode}],
                )
                return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise SandboxError(f"update sandbox: {exc.reason}") from exc

    def delete_sandbox(self, name: str) -> None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        with contextlib.suppress(ApiException), self._call("delete sandbox") as api:
            client.CustomObjectsApi(api).delete_namespaced_custom_object(
                GROUP, VERSION, self.namespace, PLURAL, name
            )

    def get_pod(self, name: str) -> dict[str, Any] | None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        try:
            with self._call("get pod") as api:
                pod = client.CoreV1Api(api).read_namespaced_pod(name, self.namespace)
                data: dict[str, Any] = api.sanitize_for_serialization(pod)
                return data
        except ApiException:
            return None

    def delete_pod(self, name: str) -> None:
        from kubernetes import client
        from kubernetes.client.rest import ApiException

        with contextlib.suppress(ApiException), self._call("delete pod") as api:
            client.CoreV1Api(api).delete_namespaced_pod(name, self.namespace)

    def exec(self, pod: str, argv: list[str], stdin: bytes | None = None) -> ExecResult:
        from kubernetes import client
        from kubernetes.client.rest import ApiException
        from kubernetes.stream import stream

        try:
            with self._call("exec") as api:
                conn = stream(
                    client.CoreV1Api(api).connect_get_namespaced_pod_exec,
                    pod,
                    self.namespace,
                    container=CONTAINER,
                    command=argv,
                    stdin=stdin is not None,
                    stdout=True,
                    stderr=True,
                    tty=False,
                    _preload_content=False,
                )
                try:
                    conn.sock.settimeout(EXEC_SILENCE_SECONDS)
                    for start in range(0, len(stdin or b""), STDIN_CHUNK):
                        conn.write_stdin((stdin or b"")[start : start + STDIN_CHUNK])
                    channels = read_channels(conn.sock)
                finally:
                    conn.close()
        except ApiException as exc:
            raise SandboxError(f"exec: the sandbox pod isn't running ({exc.reason})") from exc
        return ExecResult(
            exit_code=parse_exit_code(channels.get(_ERROR, b"")),
            stdout=channels.get(_STDOUT, b"").decode("utf-8", "replace"),
            stderr=channels.get(_STDERR, b"").decode("utf-8", "replace"),
        )


# ── Sandbox + provider ───────────────────────────────────────────────────────


class K8sSandbox(Sandbox):
    def __init__(self, name: str, api: K8sApi) -> None:
        self.id = name
        self._api = api

    async def _exec(
        self, argv: list[str], *, cwd: str, env: dict[str, str] | None
    ) -> ExecResult:
        wrapped = ["env", "-C", cwd, *(f"{k}={v}" for k, v in (env or {}).items()), *argv]
        return await asyncio.to_thread(self._api.exec, self.id, wrapped)

    async def read(self, path: str, *, max_bytes: int = MAX_READ_BYTES) -> bytes:
        full = resolve_path(path, self.workdir)
        result = await asyncio.to_thread(
            self._api.exec, self.id, ["bash", "-c", _READ, "read", full, str(max_bytes)]
        )
        if result.exit_code == _MISSING:
            raise FileNotFoundError(full)
        if result.exit_code == _IS_DIR:
            raise IsADirectoryError(full)
        if result.exit_code == _TOO_BIG:
            raise ValueError(f"{full} is {result.stdout.strip()} bytes (limit {max_bytes})")
        if not result.ok:
            raise SandboxError(f"could not read {full}: {result.output.strip()}")
        return base64.b64decode(result.stdout)

    async def write(self, path: str, data: bytes) -> None:
        full = resolve_path(path, self.workdir)
        if posixpath.basename(full) == "":
            raise ValueError(f"{full} is not a file path")
        encoded = base64.b64encode(data)
        result = await asyncio.to_thread(
            self._api.exec,
            self.id,
            ["bash", "-c", _WRITE, "write", full, str(len(encoded))],
            encoded,
        )
        if not result.ok:
            raise SandboxError(f"could not write {full}: {result.output.strip()}")


def _condition(obj: dict[str, Any] | None, kind: str) -> dict[str, Any]:
    for item in ((obj or {}).get("status") or {}).get("conditions") or []:
        if item.get("type") == kind:
            return dict(item)
    return {}


def is_ready(sandbox: dict[str, Any], pod: dict[str, Any] | None) -> bool:
    """Ready for the current spec, on a pod that isn't on its way out.

    Right after a resume the status can still describe the pod being suspended.
    """
    ready = _condition(sandbox, "Ready")
    current = int(ready.get("observedGeneration") or 0) >= int(
        sandbox["metadata"].get("generation") or 0
    )
    return (
        ready.get("status") == "True"
        and current
        and pod is not None
        and not pod["metadata"].get("deletionTimestamp")
        and (pod.get("status") or {}).get("phase") == "Running"
    )


def why_not_ready(sandbox: dict[str, Any], pod: dict[str, Any] | None) -> str:
    for container in ((pod or {}).get("status") or {}).get("containerStatuses") or []:
        waiting = (container.get("state") or {}).get("waiting")
        if waiting:
            return f"{waiting.get('reason')}: {waiting.get('message') or ''}".strip(": ")
    scheduled = _condition(pod, "PodScheduled")
    if scheduled.get("status") == "False":
        return str(scheduled.get("message") or "the pod can't be scheduled")
    return str(_condition(sandbox, "Ready").get("message") or "no status yet")


class K8sProvider:
    name = "k8s"

    def __init__(self, config: K8sConfig, api: K8sApi | None = None) -> None:
        self.config = config
        self._api = api or K8sApi(config.namespace)

    async def create(self, spec: SandboxSpec) -> Sandbox:
        name = sandbox_name(spec.session_id)
        body = manifest(spec, self.config)
        deadline = time.monotonic() + self.config.ready_timeout
        created = False
        while not created:
            try:
                await asyncio.to_thread(self._api.create_sandbox, body)
                created = True
            except Conflict:
                # Left by a run that died before saving the id: use it. One
                # that is being deleted has to go first.
                box = await self.resume(name)
                if box is not None:
                    return box
                if time.monotonic() > deadline:
                    raise SandboxError(f"the old sandbox {name} is stuck deleting") from None
                await asyncio.sleep(self.config.poll_seconds)
        try:
            await self._wait_ready(name)
        except (Exception, asyncio.CancelledError):
            # The session never learns this id, so cleanup would never find it.
            await asyncio.shield(asyncio.to_thread(self._api.delete_sandbox, name))
            raise
        return K8sSandbox(name, self._api)

    async def resume(self, sandbox_id: str) -> Sandbox | None:
        sandbox = await asyncio.to_thread(self._api.get_sandbox, sandbox_id)
        if sandbox is None or sandbox["metadata"].get("deletionTimestamp"):
            return None
        pod = await asyncio.to_thread(self._api.get_pod, sandbox_id)
        if ((pod or {}).get("status") or {}).get("phase") in ("Failed", "Succeeded"):
            # Evicted, say. The controller starts a new pod on the same volume.
            await asyncio.to_thread(self._api.delete_pod, sandbox_id)
        if (sandbox.get("spec") or {}).get("operatingMode") == "Suspended" and not (
            await asyncio.to_thread(self._api.set_operating_mode, sandbox_id, "Running")
        ):
            return None
        await self._wait_ready(sandbox_id)
        return K8sSandbox(sandbox_id, self._api)

    async def pause(self, sandbox_id: str) -> None:
        # The sweep pauses idle sandboxes again and again; re-sending is a no-op.
        await asyncio.to_thread(self._api.set_operating_mode, sandbox_id, "Suspended")

    async def destroy(self, sandbox_id: str) -> None:
        await asyncio.to_thread(self._api.delete_sandbox, sandbox_id)

    async def _wait_ready(self, name: str) -> None:
        deadline = time.monotonic() + self.config.ready_timeout
        while True:
            sandbox = await asyncio.to_thread(self._api.get_sandbox, name)
            if sandbox is None:
                raise SandboxError(f"sandbox {name} was deleted while starting")
            pod = await asyncio.to_thread(self._api.get_pod, name)
            if is_ready(sandbox, pod):
                return
            if time.monotonic() > deadline:
                raise SandboxError(
                    f"sandbox {name} wasn't ready after {self.config.ready_timeout:g}s: "
                    f"{why_not_ready(sandbox, pod)}"
                )
            await asyncio.sleep(self.config.poll_seconds)
