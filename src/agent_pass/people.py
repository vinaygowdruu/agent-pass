"""Logins for the customer and the analyst. A real bank would use its own app login instead."""

import hashlib
import hmac
import os
import secrets
import threading
from datetime import timedelta
from typing import Any

from psycopg import Connection

from agent_pass import audit
from agent_pass.db import Refused, Row, Store

_LOGIN_LOCK = 7202  # any fixed number
_CHECKS = threading.Semaphore(2)
_COST = {"n": 2**14, "r": 8, "p": 5, "maxmem": 64 * 1024 * 1024}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"{salt.hex()}:{hashlib.scrypt(password.encode(), salt=salt, **_COST).hex()}"


def _matches(password: str, stored: str) -> bool:
    salt, want = stored.split(":")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_COST).hex()
    return hmac.compare_digest(got, want)


_NOBODY = hash_password(secrets.token_hex(16))


def add(c: Connection[Any], user_id: str, name: str, role: str, password: str) -> None:
    c.execute(
        "insert into users values (%s, %s, %s, %s) on conflict (id) do nothing",
        (user_id, name, role, hash_password(password)),
    )


def login(store: Store, user_id: str, password: str) -> str:
    """The try is counted before the password is checked, so guesses sent at the same moment gain nothing."""
    now, limits = store.clock(), store.limits
    with store.pool.connection() as c:
        c.execute("select pg_advisory_xact_lock(%s)", (_LOGIN_LOCK,))
        c.execute("delete from login_failures where at <= %s", (now - timedelta(minutes=limits.login_wait_minutes),))
        n = c.execute("select count(*) as n from login_failures where user_id = %s", (user_id,)).fetchone()
        if n and n["n"] >= limits.login_tries:
            raise Refused(429, f"Too many wrong tries. Wait {limits.login_wait_minutes} minutes.")
        c.execute("insert into login_failures values (%s, %s)", (user_id, now))
        user = c.execute("select * from users where id = %s", (user_id,)).fetchone()
    with _CHECKS:
        good = _matches(password, user["password"] if user else _NOBODY)  # same work either way
    if not user:
        raise Refused(401, "Wrong name or password.")  # not logged, so made-up names cannot fill the log
    with store.pool.connection() as c:
        if good:
            token = secrets.token_urlsafe(32)
            c.execute("delete from login_failures where user_id = %s", (user_id,))
            c.execute("delete from sessions where expires < %s", (now,))
            c.execute(
                "insert into sessions values (%s, %s, %s)",
                (_digest(token), user_id, now + timedelta(minutes=limits.session_minutes)),
            )
            audit.write(c, now, user_id, "logged in")
            return token
        audit.write(c, now, user_id, "login failed")
    raise Refused(401, "Wrong name or password.")


def who(store: Store, token: str) -> Row:
    with store.pool.connection() as c:
        user = c.execute(
            "select users.id, name, role from sessions join users on users.id = user_id where token = %s and expires > %s",
            (_digest(token), store.clock()),
        ).fetchone()
    if not user:
        raise Refused(401, "Please log in.")
    return user


def logout(store: Store, token: str) -> None:
    with store.pool.connection() as c:
        c.execute("delete from sessions where token = %s", (_digest(token),))


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
