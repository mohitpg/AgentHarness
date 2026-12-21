"""The Kubernetes backend, against a fake API (no cluster needed)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest
from sandbox import ExecResult, SandboxError, SandboxSpec, make_provider
from sandbox.k8s import (
    NETWORK_LABEL,
    Conflict,
    K8sConfig,
    K8sProvider,
    K8sSandbox,
    is_ready,
    manifest,
    parse_exit_code,
    read_channels,
)
from websocket import ABNF, WebSocketConnectionClosedException

CONFIG = K8sConfig(
    image="reg/sandbox:v1",
    namespace="boxes",
    proxy_url="http://egress:3128",
    ready_timeout=0.05,
    poll_seconds=0.001,
)


class FakeApi:
    """Sandboxes become ready as soon as they are running, unless `stuck`."""

    def __init__(self) -> None:
        self.sandboxes: dict[str, dict[str, Any]] = {}
        self.pods: dict[str, dict[str, Any]] = {}
        self.execs: list[tuple[list[str], bytes | None]] = []
        self.result = ExecResult(0)
        self.stuck = False

    def _start(self, name: str) -> None:
        box = self.sandboxes[name]
        generation = box["metadata"]["generation"]
        if self.stuck:
            return
        box["status"] = {
            "conditions": [{"type": "Ready", "status": "True", "observedGeneration": generation}]
        }
        self.pods[name] = {"metadata": {}, "status": {"phase": "Running"}}

    def create_sandbox(self, body: dict[str, Any]) -> None:
        name = body["metadata"]["name"]
        if name in self.sandboxes:
            raise Conflict(name)
        self.sandboxes[name] = {**body, "metadata": {**body["metadata"], "generation": 1}}
        self._start(name)

    def get_sandbox(self, name: str) -> dict[str, Any] | None:
        return self.sandboxes.get(name)

    def set_operating_mode(self, name: str, mode: str) -> bool:
        box = self.sandboxes.get(name)
        if box is None:
            return False
        box["spec"]["operatingMode"] = mode
        box["metadata"]["generation"] += 1
        if mode == "Running":
            self._start(name)
        else:
            self.pods.pop(name, None)
        return True

    def delete_sandbox(self, name: str) -> None:
        self.sandboxes.pop(name, None)
        self.pods.pop(name, None)

    def get_pod(self, name: str) -> dict[str, Any] | None:
        return self.pods.get(name)

    def delete_pod(self, name: str) -> None:
        self.pods.pop(name, None)
        self._start(name)

    def exec(self, pod: str, argv: list[str], stdin: bytes | None = None) -> ExecResult:
        self.execs.append((argv, stdin))
        return self.result


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def provider(api: FakeApi) -> K8sProvider:
    return K8sProvider(CONFIG, api)  # type: ignore[arg-type]


# ── manifest ─────────────────────────────────────────────────────────────────


def _pod(**spec: Any) -> dict[str, Any]:
    body = manifest(SandboxSpec(session_id="s1", **spec), CONFIG)
    template: dict[str, Any] = body["spec"]["podTemplate"]
    return template


def test_pod_is_locked_down() -> None:
    spec = _pod()["spec"]
    container = spec["containers"][0]
    assert spec["runtimeClassName"] == "gvisor"
    assert spec["automountServiceAccountToken"] is False
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    assert container["resources"]["limits"]["cpu"] == "2"


def test_network_mode_is_a_label_and_only_allowlist_uses_the_proxy() -> None:
    for mode in ("none", "allowlist", "full"):
        pod = _pod(network_mode=mode)
        names = {e["name"] for e in pod["spec"]["containers"][0]["env"]}
        assert pod["metadata"]["labels"][NETWORK_LABEL] == mode
        assert ("HTTPS_PROXY" in names) == (mode == "allowlist")


def test_unknown_network_mode_gets_the_tightest_policy() -> None:
    assert _pod(network_mode="typo")["metadata"]["labels"][NETWORK_LABEL] == "none"


def test_other_runtimes_are_not_pinned_to_gvisor_nodes() -> None:
    cfg = K8sConfig(image="i", namespace="n", runtime_class="")
    spec = manifest(SandboxSpec(session_id="s1"), cfg)["spec"]["podTemplate"]["spec"]
    assert not {"runtimeClassName", "nodeSelector", "tolerations"} & spec.keys()


# ── lifecycle ────────────────────────────────────────────────────────────────


async def test_create_pause_resume_destroy(provider: K8sProvider, api: FakeApi) -> None:
    box = await provider.create(SandboxSpec(session_id="S1"))
    assert box.id == "ah-s1"

    await provider.pause(box.id)
    assert box.id not in api.pods and box.id in api.sandboxes
    resumed = await provider.resume(box.id)
    assert resumed is not None and resumed.id == box.id and box.id in api.pods

    await provider.destroy(box.id)
    assert await provider.resume(box.id) is None
    await provider.pause(box.id)  # gone: a no-op
    await provider.destroy(box.id)


async def test_create_adopts_a_leftover(provider: K8sProvider, api: FakeApi) -> None:
    first = await provider.create(SandboxSpec(session_id="s1"))
    await provider.pause(first.id)
    assert (await provider.create(SandboxSpec(session_id="s1"))).id == first.id
    assert first.id in api.pods


async def test_failed_create_leaves_nothing_behind(provider: K8sProvider, api: FakeApi) -> None:
    api.stuck = True
    with pytest.raises(SandboxError, match="wasn't ready"):
        await provider.create(SandboxSpec(session_id="s1"))
    assert api.sandboxes == {}


async def test_resume_replaces_an_evicted_pod(provider: K8sProvider, api: FakeApi) -> None:
    box = await provider.create(SandboxSpec(session_id="s1"))
    api.pods[box.id]["status"]["phase"] = "Failed"
    assert await provider.resume(box.id) is not None
    assert api.pods[box.id]["status"]["phase"] == "Running"


async def test_resume_ignores_a_sandbox_being_deleted(
    provider: K8sProvider, api: FakeApi
) -> None:
    box = await provider.create(SandboxSpec(session_id="s1"))
    api.sandboxes[box.id]["metadata"]["deletionTimestamp"] = "now"
    assert await provider.resume(box.id) is None


def test_stale_readiness_does_not_count() -> None:
    def box(observed: int) -> dict[str, Any]:
        ready = {"type": "Ready", "status": "True", "observedGeneration": observed}
        return {"metadata": {"generation": 3}, "status": {"conditions": [ready]}}

    running = {"metadata": {}, "status": {"phase": "Running"}}
    leaving = {"metadata": {"deletionTimestamp": "now"}, "status": {"phase": "Running"}}
    assert is_ready(box(3), running)
    assert not is_ready(box(2), running)
    assert not is_ready(box(3), leaving)
    assert not is_ready(box(3), None)


# ── exec and files ───────────────────────────────────────────────────────────


async def test_exec_carries_cwd_env_and_timeout(api: FakeApi) -> None:
    box = K8sSandbox("ah-s1", api)  # type: ignore[arg-type]
    await box.exec(["git", "status"], cwd="src", env={"A": "b c"}, timeout=30)
    assert api.execs[0][0] == [
        "env", "-C", "/workspace/src", "A=b c",
        "timeout", "--kill-after=5", "30s", "git", "status",
    ]  # fmt: skip


async def test_files_travel_as_base64(api: FakeApi) -> None:
    box = K8sSandbox("ah-s1", api)  # type: ignore[arg-type]
    data = bytes(range(256))
    await box.write("a/b.bin", data)
    argv, stdin = api.execs[0]
    assert stdin == base64.b64encode(data)
    assert argv[-2:] == ["/workspace/a/b.bin", str(len(stdin))]

    api.result = ExecResult(0, stdout=stdin.decode())
    assert await box.read("a/b.bin") == data


async def test_read_errors(api: FakeApi) -> None:
    box = K8sSandbox("ah-s1", api)  # type: ignore[arg-type]
    for code, error in ((44, FileNotFoundError), (45, IsADirectoryError), (46, ValueError)):
        api.result = ExecResult(code)
        with pytest.raises(error):
            await box.read("x")


def test_exit_codes() -> None:
    def failure(**extra: Any) -> bytes:
        return json.dumps({"status": "Failure", **extra}).encode()

    assert parse_exit_code(b'{"status": "Success"}') == 0
    causes = {"causes": [{"reason": "ExitCode", "message": "124"}]}
    assert parse_exit_code(failure(details=causes)) == 124
    with pytest.raises(SandboxError, match="no such file"):
        parse_exit_code(failure(message="exec: no such file"))
    with pytest.raises(SandboxError, match="closed before"):
        parse_exit_code(b"")


def test_channels_keep_characters_split_across_frames() -> None:
    snowman = "☃".encode()
    frames = [
        (ABNF.OPCODE_BINARY, b"\x01" + snowman[:1]),
        (ABNF.OPCODE_PING, b""),
        (ABNF.OPCODE_BINARY, b"\x02err"),
        (ABNF.OPCODE_BINARY, b"\x01" + snowman[1:]),
        (ABNF.OPCODE_CLOSE, b""),
    ]

    class Socket:
        def recv_data_frame(self, _control: bool) -> tuple[int, Any]:
            opcode, data = frames.pop(0)
            return opcode, SimpleNamespace(data=data)

    assert read_channels(Socket()) == {1: snowman, 2: b"err"}


def test_a_dropped_connection_ends_the_read() -> None:
    class Socket:
        def recv_data_frame(self, _control: bool) -> tuple[int, Any]:
            raise WebSocketConnectionClosedException

    assert read_channels(Socket()) == {}


def test_make_provider() -> None:
    provider = make_provider("k8s", image="i", namespace="n")
    assert provider is not None and provider.name == "k8s"
