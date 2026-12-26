"""Offline Work retrieval, adapted from the BGE Chinese semantic study."""
import hashlib
import logging
import math
import re
import threading
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

from agentguard.core.sanitizer import contains_sensitive_data
from agentguard.work.vector_index import MODEL_ASSETS, WorkVectorIndex

_lock = threading.Lock()
_logger = logging.getLogger(__name__)
_PREFIX = "为这个句子生成表示以用于检索相关文章："
_DOCUMENT_LIMIT = 256
_HANDOFF_LIMIT = 64


class ModelChecksumError(ValueError):
    """A bundled model asset differs from the version this Core supports."""


@lru_cache(maxsize=1)
def _encoder():
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    folder = Path(__file__).with_name("model")
    for name, digest in MODEL_ASSETS:
        with (folder / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ModelChecksumError(name)
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding(pad_id=tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    model = ort.InferenceSession(str(folder / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"])
    attributes = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}

    def encode(texts):
        records = tokenizer.encode_batch(texts)
        inputs = {node.name: np.asarray([getattr(record, attributes[node.name]) for record in records], dtype=np.int64)
                  for node in model.get_inputs()}
        embeddings = model.run(["last_hidden_state"], inputs)[0][:, 0, :]
        return embeddings / np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)

    return encode


def _terms(text):
    tokens = []
    for word in re.findall(r"[\u3400-\u9fff]+|[+-]?\d+(?:\.\d+)?|[a-z]+", unicodedata.normalize("NFKC", text).lower()):
        if "\u3400" <= word[0] <= "\u9fff":
            tokens.extend(word)
            tokens.extend(word[i:i+2] for i in range(len(word)-1))
        else:
            tokens.append(word)
    return Counter(tokens)


def _lexical_scores(texts, instruction):
    terms = _terms(instruction)
    corpus = [_terms(text) for text in texts]
    lengths = [doc.total() for doc in corpus]
    average = max(1.0, sum(lengths)/len(corpus))
    frequencies = Counter(term for doc in corpus for term in doc)
    return [
        sum(math.log1p((len(corpus)-frequencies[t]+0.5)/(frequencies[t]+0.5)) *
            doc[t]*2.2/(doc[t]+1.2*(0.25+0.75*length/average)) for t in terms if doc[t])
        for doc, length in zip(corpus, lengths, strict=True)
    ]


def _hybrid_rank(lexical, scores):
    """Reciprocal rank fusion of BM25 and BGE cosine, as in the local study."""
    combined = Counter()
    for values in (scores, lexical):
        for rank, idx in enumerate(sorted(range(len(values)), key=values.__getitem__, reverse=True)[:6], 1):
            if values[idx] > 0:
                combined[idx] += 1/(60+rank)
    # Exact terms (e.g. "-16 LUFS") can supply relevant excerpts even when
    # dense similarity is modest. Return supporting passages, never a verdict.
    return [i for i, _ in combined.most_common() if scores[i] >= .4 or lexical[i] >= 2.0][:3]


def _similarities(texts, query, *, index, lexical):
    # The query is ephemeral. The local index stores only normalized source vectors.
    with _lock:
        encode = _encoder()
        query_vector = encode([_PREFIX + query[:1800]])[0]
        vectors = index.vectors(texts, encode, lexical)
        return [
            sum(float(a) * float(b) for a, b in zip(query_vector, vector, strict=True))
            if vector is not None else 0.0
            for vector in vectors
        ]


def _authority(conn, work_id, requirement_version, team_id):
    row = conn.execute("""
        SELECT g.grant_revision, w.revision FROM work_context_sharing g
        JOIN works w ON w.id=g.work_id
        WHERE g.work_id=? AND g.enabled=1 AND w.requirement_version=?
    """, (work_id, requirement_version)).fetchone()
    if not row:
        return None
    if team_id is not None and not conn.execute("""
        SELECT 1 FROM work_stage_plans p JOIN work_teams m ON m.plan_id=p.id
        WHERE p.id=? AND p.work_id=? AND p.requirement_version=?
          AND p.state='ACTIVE' AND json_extract(sharing_json,'$.enabled')=1
          AND json_extract(sharing_json,'$.grant_revision')=?
    """, (team_id, work_id, requirement_version, row[0])).fetchone():
        return None
    return row


def _team_handoffs(conn, work_id, team_id):
    # General Work previews cannot read a team's private summaries or internal tasks.
    return conn.execute("""
        SELECT 'handoff',st.run_id,NULL,t.title,substr(n.summary,1,700),r.completed_at,p.requirement_version,1
        FROM work_team_nodes n
        JOIN work_stage_steps st ON st.plan_id=n.plan_id AND st.task_id=n.task_id
        JOIN work_team_members m ON m.plan_id=n.plan_id AND m.session_id=st.session_id
        JOIN work_stage_plans p ON p.id=n.plan_id
        JOIN work_tasks t ON t.id=n.task_id AND t.work_id=p.work_id
        JOIN work_runs r ON r.id=st.run_id AND r.work_id=p.work_id AND r.session_id=st.session_id
        WHERE p.work_id=? AND p.id=? AND p.state='ACTIVE'
          AND st.state='COMPLETED' AND n.kind='EXECUTE' AND trim(n.summary)<>''
          AND r.state='COMPLETED' AND r.completed_at IS NOT NULL
        ORDER BY r.completed_at DESC,st.run_id LIMIT ?
    """, (work_id, team_id, _HANDOFF_LIMIT + 1)).fetchall()


def retrieve(conn, work_id, instruction, requirement_version, exclude=(), *, team_id=None, grant_revision=None):
    """Return versioned excerpts only from this Work, labelled for interpretation."""
    authority = _authority(conn, work_id, requirement_version, team_id)
    if not authority or grant_revision is not None and grant_revision != authority[0]:
        return {"status": "OFF", "items": []}
    excluded = {(ref.kind, ref.ref_id, ref.version) for ref in exclude}
    rows = conn.execute("""
        SELECT kind, ref_id, version, title, excerpt, stamp, applies_to, latest FROM (
          SELECT 'artifact' kind, a.id ref_id, v.version version, v.title title, substr(v.body,1,700) excerpt,
                 v.created_at stamp, v.requirement_version applies_to, (v.version=a.latest_version) latest
            FROM work_artifacts a JOIN work_artifact_versions v ON v.artifact_id=a.id WHERE a.work_id=?
          UNION ALL SELECT 'review', r.id, NULL, r.decision, substr(r.body,1,700), r.created_at, s.requirement_version, 1
            FROM work_reviews r JOIN work_submissions s ON s.id=r.submission_id AND s.work_id=r.work_id WHERE r.work_id=?
          UNION ALL SELECT 'requirement', work_id, version, 'Requirement v'||version, substr(body,1,700), created_at, version, 1
            FROM work_requirements WHERE work_id=?
          UNION ALL SELECT 'task', t.id, NULL, t.title, substr(t.body,1,700), t.updated_at, NULL, 1
            FROM work_tasks t WHERE t.work_id=?
              AND NOT EXISTS (SELECT 1 FROM work_team_nodes n WHERE n.task_id=t.id)
        ) ORDER BY stamp DESC, kind, ref_id, version DESC LIMIT ?
    """, (work_id,)*4 + (_DOCUMENT_LIMIT + 1,)).fetchall()
    handoffs = _team_handoffs(conn, work_id, team_id) if team_id else []
    coverage = {
        'candidate_limit': _DOCUMENT_LIMIT, 'excerpt_limit': 700,
        'truncated': len(handoffs) > _HANDOFF_LIMIT or len(rows) + len(handoffs) > _DOCUMENT_LIMIT,
    }
    rows = [*handoffs[:_HANDOFF_LIMIT], *rows]
    candidates = [r for r in rows[:_DOCUMENT_LIMIT] if tuple(r[:3]) not in excluded and not contains_sensitive_data(r[3]+' '+r[4])]
    if not candidates:
        return {"status": "EMPTY", "items": [], "coverage": coverage}
    texts = [r[3]+'\n'+r[4] for r in candidates]
    try:
        index = WorkVectorIndex(conn, work_id, *authority, team_id, candidates)
        lexical = _lexical_scores(texts, instruction[:1800])
        scores = _similarities(texts, instruction, index=index, lexical=lexical)
        coverage["vector_index"] = index.status
        coverage["vectors_reused"] = index.reused
        coverage["unindexed"] = index.unindexed
        best = _hybrid_rank(lexical, scores)
    except ModelChecksumError as error:
        _logger.error("Bundled retrieval asset checksum mismatch: %s", error)
        return {"status": "UNAVAILABLE", "reason_code": "WORK_RETRIEVAL_MODEL_CHECKSUM", "items": [], "coverage": coverage}
    except Exception as error:  # noqa: BLE001 - optional native runtimes define nonstandard exception classes
        _logger.warning("Work retrieval unavailable (%s)", type(error).__name__)
        return {"status": "UNAVAILABLE", "reason_code": "WORK_RETRIEVAL_UNAVAILABLE", "items": [], "coverage": coverage}
    current = _authority(conn, work_id, requirement_version, team_id)
    if not current or current[0] != authority[0]:
        return {"status": "OFF", "items": []}
    items = []
    for index in best:
        kind, ref_id, version, title, body, stamp, applies_to, latest = candidates[index]
        items.append({"ref": {"kind": kind, "ref_id": ref_id, "version": version},
                      "title": title, "body": body, "updated_at": stamp, "requirement_version": applies_to,
                      "historical": not latest or applies_to is not None and applies_to != requirement_version,
                      "digest": hashlib.sha256(body.encode()).hexdigest()})
    return {"status": "READY" if items else "EMPTY", "items": items, "coverage": coverage}
