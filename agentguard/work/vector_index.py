"""Rebuildable, local Work embeddings. Source rows and grants live in the same database."""

import hashlib
import logging
import sqlite3
import struct
import time

VECTOR_INDEX_SQL = """
CREATE TABLE work_context_vectors (
    work_id TEXT NOT NULL REFERENCES works(id),
    grant_revision INTEGER NOT NULL,
    team_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('requirement','task','review','artifact','handoff')),
    ref_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    source_stamp TEXT NOT NULL,
    model_id TEXT NOT NULL,
    content_digest BLOB NOT NULL CHECK(length(content_digest)=32),
    embedding BLOB NOT NULL CHECK(length(embedding)=2048),
    last_used INTEGER NOT NULL,
    PRIMARY KEY(work_id, team_id, kind, ref_id, version),
    CHECK((kind='handoff')=(team_id<>''))
);
CREATE INDEX work_vectors_expiry ON work_context_vectors(last_used);
CREATE INDEX work_vectors_recent ON work_context_vectors(work_id,last_used);
"""
VECTOR_INDEX_DOWN_SQL = """
DROP TABLE work_context_vectors;
"""

# Bind cache keys to both exact bundled assets and the encoding convention.
MODEL_ASSETS = (
    (
        "model_quantized.onnx",
        "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    ),
    (
        "tokenizer.json",
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
)
MODEL_ID = "cls-l2-512:" + ":".join(digest for _, digest in MODEL_ASSETS)
VECTOR = struct.Struct("<512f")
WORK_LIMIT = 256
GLOBAL_LIMIT = 8192
ENCODE_LIMIT = 64
MAX_AGE = 30 * 24 * 60 * 60
_logger = logging.getLogger(__name__)


def purge_work_vectors(conn, work_id):
    """Run inside the transaction that changes the Work's sharing grant."""
    conn.execute("DELETE FROM work_context_vectors WHERE work_id=?", (work_id,))


def purge_team_vectors(conn, plan_id):
    """A closed team releases private handoff vectors, keeping ordinary Work material."""
    conn.execute("DELETE FROM work_context_vectors WHERE team_id=?", (plan_id,))


def _trim(conn, work_id):
    conn.execute(
        """DELETE FROM work_context_vectors WHERE rowid IN (
           SELECT rowid FROM work_context_vectors WHERE work_id=?
           ORDER BY last_used DESC,rowid DESC LIMIT -1 OFFSET ?)""",
        (work_id, WORK_LIMIT),
    )
    conn.execute(
        """DELETE FROM work_context_vectors WHERE rowid IN (
           SELECT rowid FROM work_context_vectors ORDER BY last_used DESC,rowid DESC LIMIT -1 OFFSET ?)""",
        (GLOBAL_LIMIT,),
    )


def collect_vectors(conn):
    """Sweep only re-creatable index records, in the existing Core collection transaction."""
    conn.execute(
        """DELETE FROM work_context_vectors AS v WHERE last_used<=? OR model_id<>?
           OR NOT EXISTS (SELECT 1 FROM work_context_sharing g WHERE g.work_id=v.work_id
                          AND g.enabled=1 AND g.grant_revision=v.grant_revision)
           OR (kind='task' AND NOT EXISTS (SELECT 1 FROM work_tasks t WHERE t.work_id=v.work_id
                       AND t.id=v.ref_id AND t.updated_at=v.source_stamp
                       AND NOT EXISTS (SELECT 1 FROM work_team_nodes n WHERE n.task_id=t.id)))
           OR (kind='requirement' AND NOT EXISTS (SELECT 1 FROM work_requirements q
                       WHERE q.work_id=v.work_id AND q.version=v.version))
           OR (kind='artifact' AND NOT EXISTS (SELECT 1 FROM work_artifacts a
                       JOIN work_artifact_versions av ON av.artifact_id=a.id
                       WHERE a.work_id=v.work_id AND a.id=v.ref_id AND av.version=v.version))
           OR (kind='review' AND NOT EXISTS (SELECT 1 FROM work_reviews r
                       WHERE r.work_id=v.work_id AND r.id=v.ref_id))
           OR (kind='handoff' AND NOT EXISTS (SELECT 1 FROM work_stage_plans p
                       JOIN work_stage_steps st ON st.plan_id=p.id
                       JOIN work_team_members m ON m.plan_id=p.id AND m.session_id=st.session_id
                       JOIN work_team_nodes n ON n.plan_id=st.plan_id AND n.task_id=st.task_id
                       WHERE p.work_id=v.work_id AND p.id=v.team_id AND p.state IN ('ACTIVE','HELD')
                       AND st.run_id=v.ref_id AND st.state='COMPLETED' AND n.kind='EXECUTE' AND n.summary<>''))""",
        (int(time.time()) - MAX_AGE, MODEL_ID),
    )


class WorkVectorIndex:
    """Load matching derived rows, then encode misses outside any write transaction."""

    def __init__(
        self, conn, work_id, grant_revision, work_revision, team_id, documents
    ):
        self.conn = conn
        self.work_id = work_id
        self.grant_revision = grant_revision
        self.work_revision = work_revision
        self.team_id = team_id or ""
        self.documents = documents
        self.status = "LOCAL"
        self.reused = 0
        self.unindexed = 0

    def _cached(self, now):
        rows = self.conn.execute(
            """SELECT team_id,kind,ref_id,version,content_digest,embedding,last_used
               FROM work_context_vectors WHERE work_id=? AND grant_revision=? AND model_id=?
               AND last_used>? AND team_id IN ('',?)""",
            (self.work_id, self.grant_revision, MODEL_ID, now - MAX_AGE, self.team_id),
        )
        return {tuple(row[:5]): row[5:] for row in rows}

    def _save(self, records):
        # Selection and encoding can span a revoke/regrant, task edit, or team closure.
        # Each insert tests the original authority in the same SQLite write statement.
        self.conn.execute("SAVEPOINT save_work_vectors")
        try:
            written = self.conn.executemany(
                """INSERT OR REPLACE INTO work_context_vectors
                    (work_id,grant_revision,team_id,kind,ref_id,version,content_digest,source_stamp,
                     model_id,embedding,last_used)
                    SELECT g.work_id,g.grant_revision,?,?,?,?,?,?,?,?,?
                    FROM work_context_sharing g JOIN works w ON w.id=g.work_id
                    WHERE g.work_id=? AND g.enabled=1 AND g.grant_revision=? AND w.revision=?
                      AND (?='' OR EXISTS (SELECT 1 FROM work_stage_plans p WHERE p.id=?
                        AND p.work_id=w.id AND p.state='ACTIVE'))""",
                records,
            )
            if written.rowcount != len(records):
                self.status = "TRANSIENT"
            _trim(self.conn, self.work_id)
        except Exception:
            self.conn.execute("ROLLBACK TO save_work_vectors")
            raise
        finally:
            self.conn.execute("RELEASE save_work_vectors")

    def vectors(self, texts, encode, lexical):
        now = int(time.time())
        try:
            cache = self._cached(now)
        except sqlite3.Error as error:
            self._degraded(error)
            cache = {}
        keys = []
        vectors = {}
        missing = {}
        priority = {}
        for row, text, score in zip(self.documents, texts, lexical, strict=True):
            kind, ref_id, version = row[:3]
            digest = hashlib.sha256(text.encode()).digest()
            team = self.team_id if kind == "handoff" else ""
            key = (team, kind, ref_id, version or 0, digest)
            keys.append(key)
            entry = cache.get(key)
            if entry:
                if isinstance(entry[0], bytes) and len(entry[0]) == VECTOR.size:
                    vector = VECTOR.unpack(entry[0])
                    if 0.999 < sum(x * x for x in vector) < 1.001:
                        vectors[digest] = vector
                        self.reused += 1
                        continue
                del cache[key]
            missing[digest] = text
            priority[digest] = max(priority.get(digest, 0.0), score)
        # Reuse every warm hit in the search window. For a cold Work, encode
        # exact keyword matches first, then progressively fill the remaining rows.
        pending = sorted(missing, key=priority.get, reverse=True)[:ENCODE_LIMIT]
        for offset in range(0, len(pending), 8):
            batch = pending[offset : offset + 8]
            vectors.update(
                zip(batch, encode([missing[key] for key in batch]), strict=True)
            )
        writes = []
        for row, key in zip(self.documents, keys, strict=True):
            if key[-1] not in vectors:
                self.unindexed += 1
                continue
            # Frequent previews should not reserve a database writer on a cache hit.
            if key in cache and cache[key][1] > now - 3600:
                continue
            blob = VECTOR.pack(*vectors[key[-1]])
            writes.append(
                (
                    *key,
                    row[5],
                    MODEL_ID,
                    blob,
                    now,
                    self.work_id,
                    self.grant_revision,
                    self.work_revision,
                    key[0],
                    key[0],
                )
            )
        if writes and self.status == "LOCAL":
            try:
                self._save(writes)
            except sqlite3.Error as error:
                self._degraded(error)
        return [vectors.get(key[-1]) for key in keys]

    def _degraded(self, error):
        self.status = "TRANSIENT"
        _logger.warning("Using transient Work embeddings (%s)", type(error).__name__)
