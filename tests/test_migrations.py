"""Tests for schema migration system."""

import sqlite3
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from agentguard.storage.db import StateDB
from agentguard.storage.migrations import Migration, MigrationEngine
from agentguard.work.models import CreateWork
from agentguard.work.service import WorkService


@pytest.mark.parametrize("already_advanced", [False, True])
def test_resource_v10_keeps_history_and_can_reopen_work(tmp_path, already_advanced):
    path = tmp_path / "state.db"
    engine = MigrationEngine(path)
    original = (10, "Workspace storage resource authority", "legacy", "7e3bde4a3a0aefbc", 3)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, name, applied_at, checksum, duration_ms)")
        assert not engine.migrate(conn, target=9)["errors"]
        conn.execute("INSERT INTO schema_migrations VALUES (?,?,?,?,?)", original)
        conn.commit()
        if already_advanced:
            # Reproduce an older upgrader that skipped Work's v10 SQL.
            for migration in engine.pending(conn):
                engine._execute_script(conn, migration.forward_sql)
                conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (migration.version,))
            conn.commit()

    db = StateDB(path)
    try:
        db.connect()
        service = WorkService(db)
        created = service.create(CreateWork(request_id=uuid4(), title="Upgrade", owner="Local", requirement="Original text"))
        db.close()
        db.connect()
        assert service.get(created["work_id"])["requirement"] == "Original text"
        assert db._conn.execute("SELECT * FROM schema_migrations WHERE version=10").fetchone() == original
        assert db._conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert engine.rollback(db._conn, 9)["errors"]
        assert service.get(created["work_id"])["title"] == "Upgrade"
    finally:
        db.close()


def test_resource_v10_partial_work_schema_stops_without_overwriting(tmp_path):
    engine = MigrationEngine(tmp_path / "state.db")
    with sqlite3.connect(engine.db_path) as conn:
        conn.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, name, applied_at, checksum, duration_ms)")
        assert not engine.migrate(conn, target=9)["errors"]
        conn.execute("INSERT INTO schema_migrations(version,name,checksum) VALUES (10,?,?)",
                     ("Workspace storage resource authority", "7e3bde4a3a0aefbc"))
        conn.execute("CREATE TABLE work_tasks(existing_data)")
        conn.execute("INSERT INTO work_tasks VALUES ('keep')")
        conn.commit()
        assert engine.migrate(conn)["errors"]
        assert conn.execute("SELECT existing_data FROM work_tasks").fetchall() == [("keep",)]
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('works','schema_resource_v10_work_bridge')").fetchone()
        assert engine.current_version(conn) == 10


class TestMigrations:
    def test_engine_creates_schema_migrations(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            assert engine.current_version(conn) == 0
            assert len(engine.pending(conn)) == 23  # v1 through v23
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_migrate_forward(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            result = engine.migrate(conn)
            assert len(result["applied"]) == 23
            assert result["errors"] == []
            assert engine.current_version(conn) == 23
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_migrate_idempotent(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.migrate(conn)
            result = engine.migrate(conn)
            assert result["applied"] == []
            assert engine.current_version(conn) == 23
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_migrate_creates_tables(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.migrate(conn)
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
            table_names = [t[0] for t in tables]
            assert "checkpoints" in table_names
            assert "blobs" in table_names
            assert "audit_events" in table_names
            assert "transactions" in table_names
            assert "evidence_ledger_events" in table_names
            assert "recovery_drills" in table_names
            assert "recovery_drill_approvals" in table_names
            assert "trusted_baselines" in table_names
            assert "trusted_baseline_candidates" in table_names
            assert "trusted_baseline_approvals" in table_names
            assert "recovery_drill_bindings" in table_names
            assert "trusted_baseline_candidate_bindings" in table_names
            assert "recovery_authorizations" in table_names
            assert "device_link_bindings" in table_names
            assert "workspace_scope_observations" in table_names
            assert "workspace_quarantine_records" in table_names
            assert "work_agent_links" in table_names
            assert "work_agent_tasks" in table_names
            assert "protection_scopes" in table_names
            assert "protection_versions" in table_names
            assert "protection_blob_refs" in table_names
            assert "protection_operations" in table_names
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_v5_rollback_does_not_own_v7_tables(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.migrate(conn)
            executed: list[str] = []
            original = engine._execute_script

            def record(connection, script):
                executed.append(script)
                original(connection, script)

            engine._execute_script = record
            result = engine.rollback(conn, 4)

            assert result["errors"] == []
            assert engine.current_version(conn) == 4
            assert any("device_link_bindings" in script for script in executed)
            assert any("recovery_authorizations" in script for script in executed)
            durable = next(
                script for script in executed if "trusted_baseline_candidates" in script
            )
            assert "trusted_baseline_approvals" in durable
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_rollback(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.migrate(conn)
            assert engine.current_version(conn) == 23
            result = engine.rollback(conn, 0)
            assert len(result["rolled_back"]) == 23
            assert engine.current_version(conn) == 0
            # Re-migrate
            engine.migrate(conn)
            assert engine.current_version(conn) == 23
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_custom_migration(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.register(Migration(4, "Custom test", "CREATE TABLE custom_test (id INTEGER)", "DROP TABLE custom_test"))
            engine.migrate(conn)
            assert engine.current_version(conn) == 23
            tables = conn.execute("SELECT name FROM sqlite_master WHERE name='custom_test'").fetchall()
            assert len(tables) == 1
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)

    def test_migration_rejects_bad_sql(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = Path(f.name)
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT, checksum TEXT, duration_ms INTEGER)")
            conn.commit()
            engine = MigrationEngine(db_path)
            engine.register(Migration(99, "Bad SQL", "CREATE TABLE invalid_sql(...)", None))
            result = engine.migrate(conn)
            assert len(result["errors"]) > 0
        finally:
            conn.close()
            db_path.unlink(missing_ok=True)
