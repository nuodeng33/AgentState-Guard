"""Run-scoped recovery uses real captures and the existing two-phase restore."""

import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentguard.api.protection import protection_router
from agentguard.execution.models import StartRun
from agentguard.recovery.workspace_permissions import (
    PermissionProof,
    PosixPermissionBackend,
    WindowsPermissionBackend,
)
from tests.test_execution_core import Provider, create_session, wait_for

pytest_plugins = ("tests.test_execution_core",)


@pytest.fixture
def scenario(setup, monkeypatch, request):
    root = setup["workspace"]
    (root / "removed.txt").write_bytes(b"restore this")
    (root / "same.txt").write_bytes(b"keep")
    runtime = setup["runtime"]
    original = Provider.start_turn

    def change(self, *args, **kwargs):
        if getattr(request, "param", None) == "rights":
            for file in (root / "same.txt", root / "A.txt"):
                if os.name == "nt":
                    backend = WindowsPermissionBackend()
                    proof = backend.capture(file)
                    values = {
                        **proof.values,
                        "attributes": proof.values["attributes"] ^ 0x2000,
                    }
                    backend.apply(file, PermissionProof(kind=proof.kind, values=values))
                else:
                    file.chmod(file.stat().st_mode ^ 0o010)
        (root / "added.txt").write_bytes(b"created")
        (root / "removed.txt").unlink()
        # Multiple captures can fall between the two endpoints.
        with runtime.protection.service() as svc:
            svc.capture(setup["scope_id"], force=True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Provider, "start_turn", change)
    runtime.start()
    wait_for(lambda: runtime.accepting, bool)
    with runtime.protection.service() as svc:
        svc.capture(setup["scope_id"], force=True)
    session = create_session(setup)
    wid = setup["work_id"]
    with runtime.service() as svc:
        rid = svc.start_run(
            wid,
            session["id"],
            StartRun(
                request_id=uuid4(),
                expected_revision=session["revision"],
                requirement_version=1,
                input="Edit.",
            ),
        )["run_id"]

    def state():
        with runtime.journal() as svc:
            return svc.run(wid, session["id"], rid)

    finished = wait_for(state, lambda row: row["state"] == "COMPLETED", timeout=16)
    app = FastAPI()
    app.include_router(protection_router(runtime.protection))
    with TestClient(app) as api:
        key = {
            "work_id": wid,
            "session_id": session["id"],
            "run_id": rid,
            "scope_id": setup["scope_id"],
        }
        path = f"/api/v1/works/{wid}/runs/{rid}/file-changes"
        result = api.get(
            path, params={"scope_id": key["scope_id"], "session_id": key["session_id"]}
        )
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        body = result.json()
        assert all(body[k] == v for k, v in key.items())
        assert (
            body["baseline_id"] == finished["baseline_id"]
            and body["version_id"] == finished["file_result"]["version_id"]
        )
        assert body["attribution"] == "UNATTRIBUTED" and body["environment"] == "NATIVE"
        assert "new contents" not in result.text
        yield api, key, body, root, runtime


def undo_preview(api, key, selection):
    return api.post(
        "/api/v1/recovery/previews",
        json={**key, "mode": "undo_run", "file_ids": selection},
    )


def confirm(api, runtime, preview):
    command = {
        "preview_id": preview["preview_id"],
        "digest": preview["digest"],
        "request_id": str(uuid4()),
    }
    result = api.post("/api/v1/recovery/operations", json=command)
    assert result.status_code == 202, result.text
    op_id = result.json()["id"]
    assert api.post("/api/v1/recovery/operations", json=command).json()["id"] == op_id
    with runtime.protection.service() as svc:
        return svc.execute(op_id)


def test_undo_run_preserves_other_files_and_can_be_reversed(scenario):
    api, key, body, root, runtime = scenario
    assert {r["relative_path"]: r["change"] for r in body["files"]} == {
        "A.txt": "MODIFIED",
        "added.txt": "ADDED",
        "removed.txt": "REMOVED",
    }
    ids = [r["file_id"] for r in body["files"]]
    result = undo_preview(api, key, ids)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["status"] == "READY" and view["mode"] == "undo_run"
    assert (
        (root / "A.txt").read_text() == "new contents"
        and (root / "added.txt").exists()
        and not (root / "removed.txt").exists()
    )
    (root / "same.txt").write_bytes(b"unrelated edit")
    operation = confirm(api, runtime, view)
    assert operation["state"] == "SUCCEEDED", operation["reason_code"]
    assert (root / "A.txt").read_text() == "old contents" and not (
        root / "added.txt"
    ).exists()
    assert (root / "removed.txt").read_bytes() == b"restore this"
    assert (root / "same.txt").read_bytes() == b"unrelated edit"
    back = api.post(
        "/api/v1/recovery/previews",
        json={
            "mode": "undo_operation",
            "operation_id": operation["id"],
            "scope_id": key["scope_id"],
            "file_ids": ids,
        },
    )
    assert back.status_code == 200 and back.json()["status"] == "READY"
    assert confirm(api, runtime, back.json())["state"] == "SUCCEEDED"
    assert (root / "A.txt").read_text() == "new contents"
    assert (root / "added.txt").read_bytes() == b"created" and not (
        root / "removed.txt"
    ).exists()


def test_undo_run_rejects_later_writes_even_before_preview(scenario):
    api, key, body, root, runtime = scenario
    selected = next(
        r["file_id"] for r in body["files"] if r["relative_path"] == "A.txt"
    )
    file = root / "A.txt"
    file.write_bytes(b"written later")
    rejected = undo_preview(api, key, [selected]).json()
    assert rejected["status"] == "CONFLICT" and not rejected["preview_id"]
    assert file.read_bytes() == b"written later"
    new = next(r["file_id"] for r in body["files"] if r["relative_path"] == "added.txt")
    accepted = undo_preview(api, key, [new]).json()
    assert accepted["status"] == "READY"
    (root / "added.txt").write_bytes(b"newer than preview")
    assert confirm(api, runtime, accepted)["state"] != "SUCCEEDED"
    assert (root / "added.txt").read_bytes() == b"newer than preview"
    assert file.read_bytes() == b"written later"


@pytest.mark.parametrize("scenario", ["rights"], indirect=True)
def test_content_only_preserves_permissions_and_rejects_permission_only_selection(
    scenario,
):
    api, key, body, root, runtime = scenario
    changes = {r["relative_path"]: r for r in body["files"]}
    assert changes["same.txt"]["change"] == "PERMISSIONS"
    assert changes["A.txt"]["change"] == "MODIFIED"
    backend = (
        WindowsPermissionBackend() if os.name == "nt" else PosixPermissionBackend()
    )
    before = {name: backend.capture(root / name) for name in ("same.txt", "A.txt")}

    def preview(name):
        return api.post(
            "/api/v1/recovery/previews",
            json={
                **key,
                "mode": "undo_run_content",
                "file_ids": [changes[name]["file_id"]],
            },
        )

    assert preview("same.txt").status_code == 422
    result = preview("A.txt")
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "READY"
    assert confirm(api, runtime, result.json())["state"] == "SUCCEEDED"
    assert (root / "A.txt").read_text() == "old contents"
    for name, proof in before.items():
        assert backend.verify(root / name, proof)


def test_only_a_matching_completed_run_and_its_changed_files_may_be_previewed(scenario):
    api, key, body, _, runtime = scenario
    first = body["files"][0]["file_id"]
    for name in key:
        altered = {**key, name: str(uuid4())}
        result = undo_preview(api, altered, [first])
        assert result.status_code == 404, result.text
    for altered in (
        {**key, "version_id": body["baseline_id"]},
        {**key, "batch_id": "no"},
        {**key, "work_id": None},
    ):
        assert undo_preview(api, altered, [first]).status_code == 422
    with runtime.protection.service() as svc:
        mid = next(
            f["file_id"]
            for f in svc._manifest(body["baseline_id"]).values()
            if f["relative_path"] == "same.txt"
        )
    assert undo_preview(api, key, [mid]).status_code == 422
    assert undo_preview(api, key, [first, first]).status_code == 422
    assert runtime.accepting
