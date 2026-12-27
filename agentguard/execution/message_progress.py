"""Reconcile public message deltas with their optional completion snapshot."""

from __future__ import annotations

import hashlib


class PendingMessages:
    """Keep unclassified Codex text off the journal and out of event subscribers.

    A null slot seals a hidden item until its own turn ends. Bound
    the temporary store even when a provider fails to finish earlier turns.
    """

    def __init__(self):
        self._slots = {}
        self._bytes = 0

    def add(self, turn, item, source, hidden, *, delta=None):
        key = (*turn, item)
        if key not in self._slots:
            if len(self._slots) >= 4096:
                raise ValueError("EXECUTION_OUTPUT_LIMIT")
            self._slots[key] = (bytearray(), None)
        slot = self._slots[key]
        if slot is None:
            return
        text, phase = slot
        if hidden:
            self._bytes -= len(text)
            self._slots[key] = None
            return
        if isinstance(delta, str) and delta:
            encoded = delta.encode()
            if self._bytes + len(encoded) > 2 * 1024 * 1024:
                raise ValueError("EXECUTION_OUTPUT_LIMIT")
            text.extend(encoded)
            self._bytes += len(encoded)
        self._slots[key] = (text, source.get("phase") or phase)

    def take(self, turn, item):
        key = (*turn, item)
        slot = self._slots.get(key)
        if slot is None:
            return None
        del self._slots[key]
        text, phase = slot
        self._bytes -= len(text)
        return text.decode(), phase

    def contains(self, turn, item):
        return self._slots.get((*turn, item)) is not None

    def items(self, turn):
        return [
            key[2]
            for key, slot in self._slots.items()
            if key[:2] == turn and slot is not None
        ]

    def discard(self, turn):
        for key in list(self._slots):
            if key[:2] == turn:
                slot = self._slots.pop(key)
                if slot is not None:
                    self._bytes -= len(slot[0])


class Message:
    """Keep a fingerprint instead of duplicating the provider's streamed text."""

    def __init__(self):
        self.phase = None
        self.done = False
        self.stream = hashlib.sha256()
        self.length = 0
        self.prefix = None

    def delta(self, text):
        if self.done:
            return ""
        self.stream.update(text.encode())
        self.length += len(text)
        return text

    def complete(self, payload):
        """Append only the unseen suffix. A repeated delta is still real text."""
        if self.done:
            return ""
        text = payload.get("text") or ""
        index = payload.get("chunk_index", 0)
        last = index + 1 == payload.get("chunk_count", 1)
        if self.length:
            if not text and not index:
                # A phase-only completion cannot replace the original deltas.
                return ""
            if self.prefix is None:
                self.prefix = hashlib.sha256()
            n = min(len(text), self.length)
            self.prefix.update(text[:n].encode())
            self.length -= n
            if self.length and not last:
                return ""
            if self.length or self.prefix.digest() != self.stream.digest():
                # Neither a different snapshot nor a truncated prefix can be
                # spliced onto the immutable journal as an authoritative answer.
                self.done = True
                return None
            text = text[n:]
        self.done = last
        return text
