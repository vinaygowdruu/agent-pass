"""Database connection and setup. Each program logs in with its own limited role."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from agent_pass import audit
from agent_pass.config import Limits

Row = dict[str, Any]
Conn = psycopg.Connection[Row]
Pool = ConnectionPool[Conn]
ROLES = ("gate", "console", "payer", "watcher")
_EVERYONE = 7301  # any fixed numbers
_CUSTOMER = 7302


class Refused(Exception):
    """A plain answer for the caller, with an HTTP code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Store:
    """What every program needs: the database, the limits and a clock."""

    pool: Pool
    limits: Limits
    clock: Callable[[], datetime] = utc_now


def open_pool(url: str, size: int = 10) -> Pool:
    return ConnectionPool(
        url,
        min_size=1,
        max_size=size,
        timeout=5,
        open=True,
        kwargs={"row_factory": dict_row, "options": "-c statement_timeout=5000 -c lock_timeout=4000"},
    )


def lock_customer(c: Conn, customer_id: str) -> None:
    """One change at a time for a customer, so limits and revoking hold when requests arrive together."""
    c.execute("select pg_advisory_xact_lock_shared(%s)", (_EVERYONE,))
    c.execute("select pg_advisory_xact_lock(%s, hashtext(%s))", (_CUSTOMER, customer_id))


def lock_everyone(c: Conn) -> None:
    """For a stop or a suspension: waits for payments being decided, and holds back new ones."""
    c.execute("select pg_advisory_xact_lock(%s)", (_EVERYONE,))


def running(c: Conn) -> Row:
    state = c.execute("select * from system_state").fetchone()
    assert state
    return state


def alert(c: Conn, now: datetime, level: str, message: str, payment_id: int | None = None) -> None:
    c.execute(
        "insert into alerts (at, level, message, payment_id) values (%s, %s, %s, %s)", (now, level, message, payment_id)
    )


def stop(c: Conn, now: datetime, who: str, reason: str) -> None:
    lock_everyone(c)
    if c.execute(
        "update system_state set running = false, reason = %s, since = %s where running returning 1", (reason, now)
    ).fetchone():
        alert(c, now, "critical", f"All agent payments are stopped. {reason}")
        audit.write(c, now, who, "stopped everything", reason=reason)


def create(admin_url: str, passwords: dict[str, str]) -> None:
    """Make the tables and the limited roles. Safe to run again."""
    here = Path(__file__)
    with psycopg.connect(admin_url) as c:
        c.execute("select pg_advisory_xact_lock(%s)", (_EVERYONE,))
        for role in ROLES:
            name = f"{role}_app"
            if not c.execute("select 1 from pg_roles where rolname = %s", (name,)).fetchone():
                c.execute(sql.SQL("create role {} login").format(sql.Identifier(name)))
            c.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(name), sql.Literal(passwords[role])))
        if not c.execute("select to_regclass('public.payments')").fetchone()[0]:  # type: ignore[index]
            c.execute(here.with_name("schema.sql").read_text("utf-8").encode())
            c.execute("insert into system_state values (1, true, 'First start', now())")
        c.execute(here.with_name("roles.sql").read_text("utf-8").encode())
