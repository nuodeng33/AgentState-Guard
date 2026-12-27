"""Regression checks for the packaged Work UI and stable public error messages."""

from importlib import import_module
from types import SimpleNamespace

import pytest

from agentguard.api import server
from agentguard.device_link.gateway import DeviceLinkGateway
from agentguard.device_link.pairing import PairState
from tests.test_device_link_core_control import _client


def test_only_public_assets_are_files_and_the_work_route_is_an_spa(
    tmp_path, monkeypatch
):
    root = tmp_path / "bundle"
    assets = root / "web_static" / "assets"
    assets.mkdir(parents=True)
    (root / "web_static" / "index.html").write_text("<title>Work</title>")
    (assets / "work.js").write_text("const loaded=true;")
    (assets / "work.css").write_text("body {color: navy}")
    (root / "web_static" / "private.txt").write_text("Never serve this file")
    monkeypatch.setattr(server, "HERE", root / "api")
    client, headers, _ = _client(tmp_path)
    try:
        js = client.get("/assets/work.js")
        assert js.status_code == 200 and js.text == "const loaded=true;"
        assert "javascript" in js.headers["content-type"]
        assert (
            client.get("/assets/work.css")
            .headers["content-type"]
            .startswith("text/css")
        )
        assert client.get("/assets/unknown.js").status_code == 404
        for route in ("/", "/?workspace=1", "/work/reader", "/private.txt"):
            response = client.get(route)
            assert (
                response.status_code == 200 and response.text == "<title>Work</title>"
            )
            assert response.headers["content-type"].startswith("text/html")
        assert client.get("/api/not-a-route", headers=headers).status_code == 404
        assert client.get("/device/v1").status_code == 404
        if hasattr(assets, "symlink_to"):
            try:
                (assets / "outside.js").symlink_to(root / "web_static" / "private.txt")
            except (OSError, NotImplementedError):
                return  # Some Windows CI runners cannot create file symlinks.
            assert client.get("/assets/outside.js").status_code == 404
    finally:
        client.close()


def test_diagnostic_failures_keep_check_and_severity_without_exception_text(
    tmp_path, monkeypatch
):
    mod = import_module("agentguard.commands.doctor")
    monkeypatch.setattr(mod, "which", lambda tool: tool != "docker")
    monkeypatch.setattr(mod, "_in_container", lambda: False)
    monkeypatch.setattr(mod, "_check_port", lambda _port: False)

    def fail(*args, **kwargs):
        raise OSError("nonpublic fixture detail")

    monkeypatch.setattr(mod, "run_command", fail)
    client, headers, _ = _client(tmp_path)
    try:
        response = client.get("/api/doctor", headers=headers)
        assert response.status_code == 200 and "nonpublic" not in response.text
        checks = {r["check"]: r for r in response.json()}
        for name in ("node", "claude", "cloudcli", "ccr", "git"):
            assert checks[name]["status"] == "FAIL"
            assert checks[name]["message"].endswith("version check failed")
    finally:
        client.close()


@pytest.mark.parametrize("confirm", [True, False])
def test_pairing_conflicts_do_not_return_the_exception(tmp_path, monkeypatch, confirm):
    client, headers, controller = _client(tmp_path)
    gateway = controller.gateway = DeviceLinkGateway("test", b"", b"")

    def conflict():
        raise ValueError("nonpublic pairing fixture detail")

    session = SimpleNamespace(
        state=PairState.SAS_PENDING, reject=conflict, confirm=conflict
    )
    monkeypatch.setattr(gateway.pairing_mgr, "get", lambda session_id: session)
    key = "a" * 32
    gateway._pair_confirmations[key] = {"android"}
    try:
        direct = gateway.pair_confirm(key, confirm)
        assert direct["code"] == 409 and "nonpublic" not in direct["error"]
        response = client.post(
            f"/api/v1/device-link/pairings/{key}/confirm",
            json={"confirm": confirm},
            headers=headers,
        )
        assert response.status_code == 409 and "nonpublic" not in response.text
        assert response.json()["reason_code"] == "PAIR_STATE_CONFLICT"
    finally:
        client.close()
