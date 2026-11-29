"""Offline Work retrieval, adapted from the BGE Chinese semantic study."""
import hashlib
import logging
import math
import re
import threading
import unicodedata
from collections import Counter, OrderedDict
from functools import lru_cache
from pathlib import Path

from agentguard.core.sanitizer import contains_sensitive_data

_lock = threading.Lock()
_vectors = OrderedDict()
_logger = logging.getLogger(__name__)
_PREFIX = "为这个句子生成表示以用于检索相关文章："


class ModelChecksumError(ValueError):
    """A bundled model asset differs from the version this Core supports."""


@lru_cache(maxsize=1)
def _encoder():
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    folder = Path(__file__).with_name("model")
    for name, digest in (
        ("model_quantized.onnx", "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
        ("tokenizer.json", "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
    ):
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


def _hybrid_rank(texts, instruction, scores):
    """Reciprocal rank fusion of BM25 and BGE cosine, as in the local study."""
    terms = _terms(instruction)
    corpus = [_terms(text) for text in texts]
    average = max(1.0, sum(c.total() for c in corpus)/len(corpus))
    frequencies = Counter(term for doc in corpus for term in doc)
    lexical = [
        sum(math.log1p((len(corpus)-frequencies[t]+0.5)/(frequencies[t]+0.5)) *
            doc[t]*2.2/(doc[t]+1.2*(0.25+0.75*doc.total()/average)) for t in terms if doc[t])
        for doc in corpus
    ]
    combined = Counter()
    for values in (scores, lexical):
        for rank, idx in enumerate(sorted(range(len(values)), key=values.__getitem__, reverse=True)[:6], 1):
            if values[idx] > 0:
                combined[idx] += 1/(60+rank)
    # Exact terms (e.g. "-16 LUFS") can supply relevant excerpts even when
    # dense similarity is modest. Return supporting passages, never a verdict.
    return [i for i, _ in combined.most_common() if scores[i] >= .4 or lexical[i] >= 2.0][:3]


def _similarities(texts, query):
    # Cache normalized embeddings only; modified tasks get a new text digest.
    with _lock:
        encode = _encoder()
        query_vector = encode([_PREFIX + query[:1800]])[0]
        vectors = []
        for offset in range(0, len(texts), 8):
            batch = texts[offset:offset+8]
            keys = [hashlib.sha256(text.encode()).digest() for text in batch]
            missing = {key: text for key, text in zip(keys, batch) if key not in _vectors}
            if missing:
                _vectors.update(zip(missing, encode(list(missing.values())), strict=True))
            for key in keys:
                _vectors.move_to_end(key)
                vectors.append(_vectors[key])
            while len(_vectors) > 256:
                _vectors.popitem(last=False)
        return [float(vector @ query_vector) for vector in vectors]


def retrieve(conn, work_id, instruction, requirement_version, exclude=()):
    """Return versioned excerpts only from this Work, labelled for interpretation."""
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
          UNION ALL SELECT 'task', id, NULL, title, substr(body,1,700), updated_at, NULL, 1
            FROM work_tasks WHERE work_id=?
        ) ORDER BY stamp DESC, kind, ref_id, version DESC LIMIT 65
    """, (work_id,)*4).fetchall()
    coverage = {'candidate_limit': 64, 'excerpt_limit': 700, 'truncated': len(rows) > 64}
    candidates = [r for r in rows[:64] if tuple(r[:3]) not in excluded and not contains_sensitive_data(r[3]+' '+r[4])]
    if not candidates:
        return {"status": "EMPTY", "items": [], "coverage": coverage}
    texts = [r[3]+'\n'+r[4] for r in candidates]
    try:
        scores = _similarities(texts, instruction)
        best = _hybrid_rank(texts, instruction[:1800], scores)
    except ModelChecksumError as error:
        _logger.error("Bundled retrieval asset checksum mismatch: %s", error)
        return {"status": "UNAVAILABLE", "reason_code": "WORK_RETRIEVAL_MODEL_CHECKSUM", "items": [], "coverage": coverage}
    except Exception as error:  # noqa: BLE001 - optional native runtimes define nonstandard exception classes
        _logger.warning("Work retrieval unavailable (%s)", type(error).__name__)
        return {"status": "UNAVAILABLE", "reason_code": "WORK_RETRIEVAL_UNAVAILABLE", "items": [], "coverage": coverage}
    items = []
    for index in best:
        kind, ref_id, version, title, body, stamp, applies_to, latest = candidates[index]
        items.append({"ref": {"kind": kind, "ref_id": ref_id, "version": version},
                      "title": title, "body": body, "updated_at": stamp, "requirement_version": applies_to,
                      "historical": not latest or applies_to is not None and applies_to != requirement_version,
                      "digest": hashlib.sha256(body.encode()).hexdigest()})
    return {"status": "READY" if items else "EMPTY", "items": items, "coverage": coverage}
