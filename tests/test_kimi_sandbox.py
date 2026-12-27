"""Synthetic contracts for the standalone Linux Kimi review sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import tomllib
from contextlib import ExitStack
from pathlib import Path

import pytest

from agentguard.execution import kimi_sandbox as sandbox

_LOOP = "http://127.0.0.1:47408/v1"
_ROOT = "https://api.moonshot.cn/v1"
_LINUX = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux file and descriptor checks"
)


def config(model="office", node="/opt/node", url=_LOOP):
    return f"node={json.dumps(node)}\nmodel={json.dumps(model)}\nbase_url={json.dumps(url)}\n".encode()


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:80/v1",
        "http://127.0.0.1:0/v1",
        "http://127.0.0.1:65536/v1",
        "http://127.0.0.1:80/v1/",
        "http://127.0.0.1:8080/v1?access",
        "https://api.moonshot.ai.evil.invalid/v1",
        "https://api.moonshot.cn@unrelated.invalid/v1",
        "https://api.moonshot.ai:443/v1",
        "http://api.moonshot.cn/v1",
        "https://api.moonshot.ai/v1#changed",
    ],
)
def test_profile_rejects_unlisted_endpoints(url):
    with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
        sandbox._settings(config(url=url))


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff",
        b"invalid",
        b"mode='unsafe'",
        config(node="node"),
        config(node="/bin/../node"),
        config(node="/bin//node"),
        config(model="/login"),
        config(model="SK-not-a-model-id"),
        config(model="command\nnext"),
        config(model="a" * 81),
        config() + b"[hooks]\n",
        config() + b"api_key=''\n",
        config() + b"model='other'\n",
        config() + b"[tools]\nenabled=[]\n",
    ],
)
def test_profile_rejects_untrusted_input(raw):
    with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
        sandbox._settings(raw)


def test_remote_auth_and_tool_policy():
    for url in (_ROOT, "https://api.moonshot.ai/v1"):
        with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_AUTH_REQUIRED"):
            sandbox._settings(config(url=url))
    profile = tomllib.loads(sandbox._profile(sandbox._settings(config())).decode())
    assert profile["telemetry"] is False and profile["watch"]["enabled"] is False
    assert profile["tools"]["enabled"] == ["AsgUnregisteredNoTool"]
    assert "hooks" not in profile
    assert profile["providers"]["review"]["base_url"] == _LOOP


@pytest.mark.parametrize("probe", [True, False])
def test_only_sealed_profile_carries_explicit_grant(monkeypatch, probe):
    injected = secrets.token_hex(24)
    cfg = sandbox._settings(
        config(url=_ROOT) + f"api_key={json.dumps(injected)}".encode()
    )
    mounted = []

    def record(stack, data):
        mounted.append(data)
        return 10 + len(mounted)

    monkeypatch.setattr(sandbox, "_fd", record)
    monkeypatch.setattr(
        sandbox.socket,
        "getaddrinfo",
        lambda *args: [(None, None, None, None, ("192.0.2.1", 443))],
    )
    with ExitStack() as stack:
        args, _, port = sandbox._command(
            stack, cfg, (b"fixed-entry", b"fixed-manifest"), b"fixed-node", probe=probe
        )
    assert port == 443 and "--clearenv" in args and "--seccomp" in args
    assert "--unshare-pid" in args or "--unshare-all" in args
    assert "--bind" not in args and "--bind-data" not in args
    assert ("--share-net" in args) is (not probe)
    assert injected not in str(args) and cfg["node"] not in args
    assert sum(injected.encode() in (v or b"") for v in mounted) == int(not probe)
    assert "/state/SYSTEM.md" in args and sandbox._REVIEW in mounted
    assert args[-1] == (sandbox._PROBE if probe else "acp")


def test_helper_is_standalone_and_returns_one_safe_failure():
    source = Path(sandbox.__file__).read_text(encoding="utf8")
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", source, "serve", "/missing", "/missing"],
        capture_output=True,
        check=True,
        timeout=15,
    )
    assert not result.stderr and len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) in [
        {"ok": False, "reason_code": "KIMI_TEXT_PROFILE_UNVERIFIED"},
        {"ok": False, "reason_code": "KIMI_REVIEW_SANDBOX_UNAVAILABLE"},
    ]


@pytest.fixture
def registry(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    entry = root / "dist" / "main.mjs"
    entry.parent.mkdir()
    node = root / "node"
    package = root / "package.json"
    for name, path in [("_NODE", node), ("_ENTRY", entry), ("_PACKAGE", package)]:
        body = path.name.encode()
        path.write_bytes(body)
        path.chmod(0o700)
        monkeypatch.setattr(
            sandbox, name, (len(body), hashlib.sha256(body).hexdigest())
        )
    grant = root / "review.toml"
    grant.write_bytes(config(node=str(node)))
    grant.chmod(0o600)
    return entry, grant


@_LINUX
@pytest.mark.parametrize("mode", [0o400, 0o644, 0o660, 0o700, 0o604])
def test_grant_requires_owner_only_regular_0600(registry, mode):
    entry, grant = registry
    grant.chmod(mode)
    with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
        sandbox._verified(str(entry), str(grant))


@_LINUX
def test_reject_links_fifo_and_foreign_owners(registry, monkeypatch):
    _, grant = registry
    symlink = grant.with_name("link")
    symlink.symlink_to(grant)
    directory = grant.with_name("dir")
    directory.symlink_to(grant.parent, target_is_directory=True)
    pipe = grant.with_name("pipe")
    os.mkfifo(pipe, 0o600)
    for invalid in (symlink, directory / grant.name, pipe):
        with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
            sandbox._file(str(invalid))
    alias = grant.with_name("alias")
    os.link(grant, alias)
    with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
        sandbox._file(str(grant))
    alias.unlink()
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: grant.stat().st_uid + 1)
    with pytest.raises(sandbox.Refused, match="KIMI_REVIEW_CONFIG_REQUIRED"):
        sandbox._file(str(grant))


@_LINUX
@pytest.mark.parametrize("part", ["node", "dist/main.mjs", "package.json"])
def test_recheck_files_before_serving(registry, part):
    entry, grant = registry
    path = grant.parent / part
    original = sandbox._verified(str(entry), str(grant))[0]
    data = path.read_bytes()
    path.write_bytes(data.swapcase())
    with pytest.raises(sandbox.Refused, match="KIMI_TEXT_PROFILE_UNVERIFIED"):
        sandbox._verified(str(entry), str(grant))
    fresh = path.with_name("fresh")
    fresh.write_bytes(data)
    fresh.chmod(0o700)
    fresh.replace(path)
    assert sandbox._verified(str(entry), str(grant))[0] != original


@_LINUX
def test_probe_redacts_grant_and_replacement_prevents_serve(registry, monkeypatch):
    entry, grant = registry

    def install():
        temporary = grant.with_name("new")
        material = secrets.token_hex(16)
        temporary.write_bytes(
            config(url=_ROOT, node=str(grant.parent / "node"))
            + f"api_key={json.dumps(material)}\n".encode()
        )
        temporary.chmod(0o600)
        temporary.replace(grant)
        return material

    first = install()
    monkeypatch.setattr(
        sandbox.os, "uname", lambda: type("Host", (), {"machine": "x86_64"})()
    )
    monkeypatch.setattr(sandbox, "_limit_network", lambda p: None)
    monkeypatch.setattr(sandbox, "_fd", lambda *a: 100)

    def dry(cmd, **kwargs):
        assert cmd[-1] == sandbox._PROBE and "acp" not in cmd and kwargs["env"] == {}
        assert first not in str(cmd)
        return subprocess.CompletedProcess(cmd, 0, b"restricted")

    monkeypatch.setattr(sandbox.subprocess, "run", dry)
    probe = sandbox._launch(["probe", str(entry), str(grant)])
    assert set(probe) == {"ok", "identity", "model", "base_url"} and probe["ok"] is True
    assert first not in str(probe) and len(probe["identity"]) == 64

    def wrong(*args, **kwargs):
        pytest.fail(
            "check must never prepare execution, access a network or launch processes"
        )

    monkeypatch.setattr(sandbox, "_command", wrong)
    monkeypatch.setattr(sandbox, "_limit_network", wrong)
    monkeypatch.setattr(sandbox.subprocess, "run", wrong)
    monkeypatch.setattr(sandbox.socket, "getaddrinfo", wrong)
    monkeypatch.setattr(sandbox.os, "execve", wrong)
    assert (
        sandbox._launch(["check", str(entry), str(grant), probe["identity"]]) == probe
    )
    install()
    for mode in ("check", "serve"):
        with pytest.raises(sandbox.Refused, match="KIMI_TEXT_PROFILE_UNVERIFIED"):
            sandbox._launch([mode, str(entry), str(grant), probe["identity"]])


@_LINUX
@pytest.mark.parametrize(
    "part", ["node", "dist/main.mjs", "package.json", "review.toml"]
)
def test_fast_check_refuses_changed_material_or_missing_identity(
    registry, monkeypatch, part
):
    entry, grant = registry
    monkeypatch.setattr(
        sandbox.os, "uname", lambda: type("Host", (), {"machine": "x86_64"})()
    )
    identity = sandbox._verified(str(entry), str(grant))[0]
    check = ["check", str(entry), str(grant)]
    assert sandbox._launch([*check, identity])["identity"] == identity
    for tail in ([], [""], ["0" * 64], [identity, identity]):
        with pytest.raises(sandbox.Refused):
            sandbox._launch([*check, *tail])
    changed = grant.parent / part
    if part == "review.toml":
        changed.chmod(0o644)
    else:
        changed.write_bytes(changed.read_bytes().swapcase())
    with pytest.raises(sandbox.Refused):
        sandbox._launch([*check, identity])


@_LINUX
def test_anonymous_files_are_sealed():
    with ExitStack() as stack:
        fd = sandbox._fd(stack, b"readonly")
        assert os.read(fd, 100) == b"readonly"
        with pytest.raises(OSError):
            os.write(fd, b"changed")
        with pytest.raises(OSError):
            os.ftruncate(fd, 0)
    with pytest.raises(OSError):
        os.fstat(fd)
