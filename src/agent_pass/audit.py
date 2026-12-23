"""An add-only log. Each row carries the hash of the one before, so an edit anywhere breaks the chain."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from psycopg import Connection

LOCK = 7201  # any fixed number: one writer at a time


def _hash(before: bytes, n: int, at: datetime, who: str, action: str, detail: str) -> bytes:
    text = json.dumps([n, at.astimezone(UTC).isoformat(), who, action, detail])
    return hashlib.sha256(before + text.encode()).digest()


def write(c: Connection[Any], now: datetime, who: str, action: str, **detail: Any) -> None:
    c.execute("select pg_advisory_xact_lock(%s)", (LOCK,))
    last = c.execute("select n, hash from audit_log order by n desc limit 1").fetchone()
    n, before = (last["n"] + 1, bytes(last["hash"])) if last else (1, b"")
    text = json.dumps(detail, sort_keys=True, default=str)
    c.execute(
        "insert into audit_log (n, at, who, action, detail, hash) values (%s, %s, %s, %s, %s, %s)",
        (n, now, who, action, text, _hash(before, n, now, who, action, text)),
    )


def check(c: Connection[Any], known: tuple[int, bytes] | None = None, full: bool = True) -> str | None:
    """None if intact, otherwise what is wrong. `known` is a row number and hash saved elsewhere."""
    return read(c, known, full)[0]


def read(
    c: Connection[Any], known: tuple[int, bytes] | None = None, full: bool = True
) -> tuple[str | None, tuple[int, bytes]]:
    """(what is wrong, the last row that was checked). With full=False, only rows after `known` are read."""
    n, before = 0, b""
    if known:
        row = c.execute("select hash from audit_log where n = %s", (known[0],)).fetchone()
        if not row:
            last = c.execute("select coalesce(max(n), 0) as n from audit_log").fetchone()
            return f"rows after {last['n'] if last else 0} were removed", known
        if bytes(row["hash"]) != known[1]:
            return f"row {known[0]} does not match the saved copy", known
        if not full:
            n, before = known
    with c.cursor(name="log") as rows:  # read in pieces, so a long log does not fill the memory
        rows.itersize = 5000
        for r in rows.execute("select * from audit_log where n > %s order by n", (n,)):
            if r["n"] != n + 1:
                return f"row {n + 1} is missing", (n, before)
            if _hash(before, r["n"], r["at"], r["who"], r["action"], r["detail"]) != bytes(r["hash"]):
                return f"row {r['n']} was changed", (n, before)
            n, before = r["n"], bytes(r["hash"])
    return None, (n, before)
