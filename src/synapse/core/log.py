"""The event log: the single source of truth.

Everything Synapse knows is a fold over this log. A record is never edited or
deleted, and each one carries the hash of the record before it, so a damaged or
altered log is detected instead of silently producing wrong state.

Durability: the file is SQLite in WAL mode with ``synchronous=FULL``. When
``append`` returns, the records are on disk. Records passed in one call are
committed together or not at all, so a crash can never leave half a decision.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
FORMAT = 1  # goes up whenever the meaning of a record changes


def canonical(value: Any) -> str:
    """One byte-exact text form per value, so equal data always hashes equally."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    ts: float
    kind: str
    data: dict[str, Any]
    hash: str

    def to_wire(self) -> dict[str, Any]:
        return {"seq": self.seq, "ts": self.ts, "kind": self.kind, "data": self.data, "hash": self.hash}

    @classmethod
    def from_wire(cls, raw: dict[str, Any]) -> Event:
        return cls(raw["seq"], raw["ts"], raw["kind"], raw["data"], raw["hash"])


def chain_hash(prev: str, seq: int, ts: float, kind: str, body: str) -> str:
    return hashlib.sha256(f"{FORMAT}\n{prev}\n{seq}\n{ts!r}\n{kind}\n{body}".encode()).hexdigest()


class CorruptLog(Exception):
    """The log is damaged, altered, or newer than this program."""


class EventLog:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        # Autocommit mode: transactions are opened explicitly in append().
        self._db = sqlite3.connect(self.path, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            " seq INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL,"
            " body TEXT NOT NULL, hash TEXT NOT NULL)"
        )
        found = self._db.execute("PRAGMA user_version").fetchone()[0]
        if found > FORMAT:
            raise CorruptLog(f"this log was written by a newer Synapse (format {found}); please update")
        self._db.execute(f"PRAGMA user_version={FORMAT}")
        row = self._db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        self.head_seq, self.head_hash = row if row else (0, GENESIS)

    def append(self, drafts: Sequence[tuple[str, dict[str, Any]]], ts: float | None = None) -> list[Event]:
        """Commit all drafts as one atomic, durable transaction."""
        if not drafts:
            return []
        ts = time.time() if ts is None else ts
        seq, prev = self.head_seq, self.head_hash
        events: list[Event] = []
        rows = []
        for kind, data in drafts:
            seq += 1
            body = canonical(data)
            prev = chain_hash(prev, seq, ts, kind, body)
            # Decode the stored text so live state and replayed state see the same value.
            events.append(Event(seq, ts, kind, json.loads(body), prev))
            rows.append((seq, ts, kind, body, prev))
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.executemany("INSERT INTO events VALUES (?,?,?,?,?)", rows)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self.head_seq, self.head_hash = seq, prev
        return events

    def read(self, after: int = 0) -> Iterator[Event]:
        cursor = self._db.execute("SELECT seq, ts, kind, body, hash FROM events WHERE seq > ? ORDER BY seq", (after,))
        for seq, ts, kind, body, digest in cursor:
            yield Event(seq, ts, kind, json.loads(body), digest)

    def read_verified(self) -> Iterator[Event]:
        """Read from the beginning, raising CorruptLog at the first bad record."""
        prev, expected = GENESIS, 1
        cursor = self._db.execute("SELECT seq, ts, kind, body, hash FROM events ORDER BY seq")
        for seq, ts, kind, body, digest in cursor:
            if seq != expected:
                raise CorruptLog(f"record {expected} is missing")
            if chain_hash(prev, seq, ts, kind, body) != digest:
                raise CorruptLog(f"record {seq} does not match its hash")
            yield Event(seq, ts, kind, json.loads(body), digest)
            prev, expected = digest, seq + 1

    def close(self) -> None:
        self._db.close()
