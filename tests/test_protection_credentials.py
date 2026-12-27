"""Directory privacy decisions use only disposable fixtures, never a provider profile."""

import base64
import hashlib
from contextlib import closing
from uuid import uuid4

import pytest

from agentguard.execution.models import ContextRef
from agentguard.execution.team_files import _Snapshots
from agentguard.recovery import protection, protection_helper, workspace_policy
from agentguard.recovery.protection import ProtectionError
from agentguard.recovery.protection_domains import _helper_source
from tests.test_protection_core import _enroll, _file_ids, _service

pytest_plugins = ("tests.test_execution_core",)

PRIVATE = {
    ".env.local": b"SETTING=fixture-local",
    ".ENV.PRODUCTION.LOCAL": b"SETTING=fixture-production",
    "config/.CoDeX/AUTH.JSON": b'{"opaque":"synthetic-credential-container"}',
    ".dsh/.credentials.yaml": b"fixture: no real credentials",
    "local/kimi-review.toml": b'model = "review"',
    "private/grant.toml": b'"api_key" = "x.y/+"',
    "private/local-grant": b"api_key = 'a+'",
    "agent/.CREDENTIALS.YML": b"fixture: alternate extension",
    "app.json": b'{"access_token":"synthetic-access-value"}',
    "nested/config.json": b'{"clientSecret":"synthetic-client-value"}',
    "local.json": b'{"OPENAI_API_KEY":"synthetic-api-value"}',
    "preferences.json": b'{"password":"synthetic-password"}',
    "short.json": b'{"password":"demo"}',
    "profile.json": '{"refresh_token":"synthetic-windows-value"}'.encode("utf-16"),
}

PUBLIC = {
    ".env.example": b"SERVER=localhost",
    "docs/.env.sample": b"PORT=3000",
    "web/auth.json": b'{"login":true}',
    "settings.json": b'{"tokens":100, "password_required":true, "token_count":"120", "password":{"type":"string"}}',
    "ordinary.md": b"Notes about .env.local and authorization.",
    "config.example.toml": b'api_key = ""',
    "effective.env.local": b"Not an environment file",
    "tokenizer.json": b'{"token_type":"wordPiece"}',
    "blank.json": b'{"password":"","access_token":null,"apiKey":false}',
}


def files(root):
    for name, body in {**PRIVATE, **PUBLIC}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)


def test_native_and_helper_scans_allow_templates_but_never_ship_credential_bytes(
    tmp_path,
):
    project = tmp_path / "project"
    files(project)
    with closing(_service(tmp_path)) as svc:
        scope, version = _enroll(svc, project)
        binding = svc.domains.register("local", str(project))
        for scan in (svc.domains.scan(binding), protection_helper._scan(project)):
            assert scan["complete"]
            entries = {entry["relative_path"]: entry for entry in scan["entries"]}
            for name, body in PRIVATE.items():
                entry = entries[name]
                assert entry["category"] == "audit_only", name
                assert "content_b64" not in entry
                assert entry["content_digest"] == hashlib.sha256(body).hexdigest()
            for name, body in PUBLIC.items():
                assert entries[name]["category"] == "restorable", name
                assert base64.b64decode(entries[name]["content_b64"]) == body
        ids = _file_ids(svc, version)
        for name, body in PRIVATE.items():
            sha = hashlib.sha256(body).hexdigest()
            assert (
                svc.conn.execute(
                    "SELECT 1 FROM blobs WHERE sha256=?", (sha,)
                ).fetchone()
                is None
            )
            with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
                svc.file_content(scope, version, ids[name])
            with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
                svc.preview(scope, "restore_version", [ids[name]], version_id=version)
        for name, body in PUBLIC.items():
            payload = svc.file_content(scope, version, ids[name])
            assert base64.b64decode(payload["content_b64"]) == body


def test_standalone_helper_contains_the_same_rules():
    # The shipped reader is assembled from audited Python sources, with no
    # dependency on installing agentguard in the destination environment.
    assembled = _helper_source()
    compile(assembled, "protection-helper", "exec")
    assert "def sensitive_file(" in assembled and "def sensitive_path(" in assembled
    assert protection_helper.sensitive_path(r"folder\.CODEX\AuTh.JSoN")
    assert protection_helper.sensitive_path("auth.json")
    assert not protection_helper.sensitive_path("docs/auth.json")


def test_legacy_checkpoint_import_downgrades_only_the_credential(tmp_path, monkeypatch):
    from tests import test_workspace_checkpoint as checkpoints

    project = tmp_path / "project"
    project.mkdir()
    (project / ".env.local").write_bytes(PRIVATE[".env.local"])
    (project / "report.txt").write_bytes(b"ordinary fixture")
    monkeypatch.setattr(checkpoints, "_CLIENTS", [])
    client, headers, _ = checkpoints._client(tmp_path, project)
    try:
        with monkeypatch.context() as legacy:
            legacy.setattr(workspace_policy, "sensitive_file", lambda *_: False)
            result = client.post(
                "/api/v1/recovery/checkpoints", json={}, headers=headers
            )
            assert result.status_code == 200, result.text
            checkpoint = result.json()["checkpoint_id"]
        root = "/api/v1/protection/scopes"
        scope = client.post(
            root,
            json={
                "source_id": "local",
                "path": str(project),
                "request_id": "privacy-import",
            },
            headers=headers,
        )
        assert scope.status_code == 201, scope.text
        target = root + "/" + scope.json()["scope_id"]
        result = client.post(
            f"{target}/checkpoints/{checkpoint}/import", json={}, headers=headers
        )
        assert result.status_code == 200, result.text
        version = result.json()["version_id"]
        listing = client.get(target + "/versions", headers=headers).json()["items"]
        imported = next(item for item in listing if item["id"] == version)
        entries = {entry["relative_path"]: entry for entry in imported["files"]}
        assert entries[".env.local"]["category"] == "audit_only"
        assert entries["report.txt"]["category"] == "restorable"
        endpoint = f"{target}/versions/{version}/files/"
        refused = client.get(
            endpoint + entries[".env.local"]["file_id"], headers=headers
        )
        assert refused.status_code == 409 and "content_b64" not in refused.text
        accepted = client.get(
            endpoint + entries["report.txt"]["file_id"], headers=headers
        )
        assert base64.b64decode(accepted.json()["content_b64"]) == b"ordinary fixture"
    finally:
        client.__exit__(None, None, None)


def test_stale_remote_reader_is_rechecked_before_a_new_blob_is_saved(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    files(project)
    with closing(_service(tmp_path)) as svc:
        with monkeypatch.context() as old_reader:
            old_reader.setattr(workspace_policy, "sensitive_file", lambda *_: False)
            old_reader.setattr(protection_helper, "sensitive_file", lambda *_: False)
            scope, version = _enroll(svc, project)
        for entry in svc.version(version)["files"]:
            if entry["relative_path"] in PRIVATE:
                assert entry["category"] == "audit_only"
                assert not svc.conn.execute(
                    "SELECT 1 FROM protection_blob_refs WHERE scope_id=? AND sha256=?",
                    (scope, entry["content_digest"]),
                ).fetchone()


@pytest.mark.parametrize("name", [".env.local", "app.json"])
def test_legacy_sensitive_bytes_are_blocked_without_changing_the_old_manifest_or_other_files(
    setup, monkeypatch, name
):
    project = setup["workspace"]
    privacy_file = project / name
    ordinary = project / "A.txt"
    privacy_file.write_bytes(PRIVATE[name])
    runtime = setup["runtime"]
    scope = setup["scope_id"]
    with runtime.service() as svc:
        guard = svc.protection
        guard.link(setup["work_id"], "scope", scope, None, str(uuid4()), 1)
        with monkeypatch.context() as legacy:
            # Simulate a stored version and approval preview made by an older
            # release. Only this fixture's synthetic policy is weakened.
            for module in (workspace_policy, protection_helper, protection):
                legacy.setattr(module, "sensitive_file", lambda *_: False)
            legacy.setattr(protection, "sensitive_path", lambda *_: False)
            version = guard.capture(scope, force=True)["version_id"]
            ids = _file_ids(guard, version)
            file_id = ids[name]
            old = guard._manifest(version)
            assert old[file_id]["category"] == "restorable"
            privacy_file.unlink()
            ordinary.write_bytes(b"new local edit")
            after = guard.capture(scope, force=True)["version_id"]
            preview = guard.preview(
                scope, "restore_version", [file_id], version_id=version
            )
        protected = old[file_id]

        def retained():
            return guard.conn.execute(
                "SELECT ref_count FROM blobs WHERE sha256=?",
                (protected["content_digest"],),
            ).fetchone()[0]

        before = retained()
        with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
            guard.file_content(scope, version, file_id)
        with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
            guard.diff(scope, file_id, version, after)
        with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
            guard.preview_diff(preview["preview_id"], file_id)
        with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
            svc._contexts(
                setup["work_id"],
                [
                    ContextRef(
                        kind="file", ref_id=scope, version_id=version, file_id=file_id
                    )
                ],
            )
        with pytest.raises(ProtectionError, match="PROTECTION_FILE_NOT_RESTORABLE"):
            _Snapshots(svc, {name}).content(protected)
        blocked = "PROTECTION_(FILE_NOT_RESTORABLE|SENSITIVE_CONTENT_NOT_STORED)"
        with pytest.raises(ProtectionError, match=blocked):
            guard.preview(scope, "restore_version", [file_id], version_id=version)
        with pytest.raises(ProtectionError, match=blocked):
            guard.queue_restore(preview["preview_id"], preview["digest"], str(uuid4()))
        assert guard._manifest(version) == old and retained() == before
        assert not privacy_file.exists() and ordinary.read_bytes() == b"new local edit"
        old_read = guard.file_content(scope, version, ids["A.txt"])
        assert base64.b64decode(old_read["content_b64"]) == b"old contents"
        unaffected = guard.preview(
            scope, "restore_version", [ids["A.txt"]], version_id=version
        )
        assert unaffected["status"] == "READY"
        assert ordinary.read_bytes() == b"new local edit" and not privacy_file.exists()
