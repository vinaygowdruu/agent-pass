"""Operator commands for incidents. They use the database owner's login, which the running system never has.

docs/runbook.md says when to use each one. Every change is written to the audit log with your name.

  report [HOURS]            what happened, from the database (default 24 hours)
  new-agent-key AGENT NAME  replace a stolen agent key, and close its open payments
  new-permit-key NAME       make a new key pair for the payer and the bank
  new-password USER NAME    replace a login's password, end its sessions, and revoke that customer's passes
  new-bank-list NAME        the bank has confirmed that its list starts again from 1
  after-restore NAME        after restoring a backup, before anything else
"""

import base64
import json
import os
import re
import secrets
import sys
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from agent_pass import audit, people
from agent_pass.db import Conn, Row, lock_everyone, running, stop
from agent_pass.rules import rupees
from agent_pass.signing import new_key

ZONE = ZoneInfo("Asia/Kolkata")
OUR_REF = re.compile("AP-[0-9]{1,18}")
QUIET = re.compile("asked: .*|permit made|bank answered|bank did not answer|matched|logged in|closed|paid")


class Problem(Exception):
    """Nothing was changed."""


def report(c: Conn, now: datetime, hours: str = "24") -> str:
    try:
        since = now - timedelta(hours=float(hours))
    except (ValueError, OverflowError):
        raise Problem("Give a number of hours, such as 2.") from None
    state = running(c)
    out = [
        f"Report for the last {hours} hours, made {_at(now)}. Times are India time.",
        "",
        f"Agent payments are {'running' if state['running'] else 'STOPPED'} since {_at(state['since'])}: {state['reason']}",
    ]
    unknown = c.execute(
        "select * from bank_payments where payment_id is null and seen_at >= %s order by seen_at, abs(seq)", (since,)
    ).fetchall()
    if unknown:
        out += ["", "MONEY THAT NO PASS ALLOWED. Call the bank now, with these numbers"]
        out += [_unknown(t) for t in unknown]
    out += ["", "Payments asked for"]
    out += [
        f"  {r['agent_id']:<16} {r['state']:<8} {r['n']:>6}  {rupees(r['paise'])}"
        for r in c.execute(
            """select agent_id, state, count(*) as n, sum(amount_paise)::bigint as paise from payments
               where requested_at >= %s group by agent_id, state order by agent_id, state""",
            (since,),
        )
    ]
    refused = c.execute(
        "select agent_id, rule, reason from payments where state = 'REFUSED' and requested_at >= %s", (since,)
    ).fetchall()
    if refused:
        out += ["", "Why requests were refused"]
        why = Counter((r["agent_id"], r["rule"], r["reason"]) for r in refused)
        out += [f"  {n} x {agent}, {rule}: {reason}" for (agent, rule, reason), n in why.most_common(8)]
    off = c.execute("select id from agents where suspended order by id").fetchall()
    out += ["", f"Suspended agents: {', '.join(r['id'] for r in off) or 'none'}"]
    rows = c.execute("select * from audit_log where at >= %s order by n", (since,)).fetchall()
    rows = [r for r in rows if not QUIET.fullmatch(r["action"])]
    out += ["", "What people and the system did"]
    out += [f"  {_at(r['at'])}  {r['who']:<12} {r['action']} {_plain(r['detail'])}".rstrip() for r in rows[-60:]]
    return "\n".join(out)


def _at(t: datetime) -> str:
    return t.astimezone(ZONE).strftime("%d %b %H:%M:%S")


def _plain(detail: str) -> str:
    return ", ".join(f"{k} {v}" for k, v in json.loads(detail).items())


def _unknown(t: Row) -> str:
    what = "Treat it as theft"
    if OUR_REF.fullmatch(t["bank_ref"]):
        what += ", unless a backup was restored and the biller confirms the bill"
    return (
        f"  bank's number {abs(t['seq'])}, {rupees(t['amount_paise'])}, account ending {t['account_ending']}, "
        f"reference {t['bank_ref'] or 'none'}, bill {t['bill'] or 'none'}, seen {_at(t['seen_at'])}. {what}"
    )


def _close_open(c: Conn, now: datetime, where: str, value: str, reason: str) -> int:
    """Close what has not left yet. What is on its way is settled by the bank's own list."""
    return c.execute(
        f"update payments set state = 'CLOSED', rule = '', reason = %s, ended_at = %s where {where} = %s and state in ('WAITING', 'READY')",  # noqa: S608 - `where` is written below, never given
        (reason, now, value),
    ).rowcount


def new_agent_key(c: Conn, now: datetime, agent: str, by: str) -> str:
    """Payments on their way were signed with the old key, and the watcher still has to check them with it."""
    lock_everyone(c)
    known = c.execute("select id from agents where id = %s", (agent,)).fetchone()
    if not known:
        names = ", ".join(r["id"] for r in c.execute("select id from agents order by id"))
        raise Problem(f"There is no agent with this name. Agents: {names}.")
    leaving = c.execute(
        "select count(*) as n from payments where agent_id = %s and state = 'SENDING'", (agent,)
    ).fetchone()
    if leaving and leaving["n"]:
        raise Problem(
            f"{leaving['n']} payments of this agent are on their way. Suspend the agent now, wait two minutes, and try again."
        )
    private, public = new_key()
    c.execute("update agents set public_key = %s where id = %s", (base64.b64decode(public), agent))
    closed = _close_open(c, now, "agent_id", agent, "The agent's key was replaced.")
    audit.write(c, now, by, "agent key replaced", agent=agent, open_payments_closed=closed)
    name = agent.upper().replace("-", "_")
    return (
        f"The old key of {agent} no longer works, and {closed} open payments were closed. Put these lines in .env, in place of the old ones:\n"
        f"{name}_PRIVATE_KEY={private}\n{name}_PUBLIC_KEY={public}"
    )


def new_permit_key(c: Conn, now: datetime, by: str) -> str:
    private, public = new_key()
    audit.write(c, now, by, "new permit key made")
    return (
        "Nothing has changed yet. Put these lines in .env, in place of the old ones, then run: docker compose up -d\n"
        "At a real bank, the bank must also be told to accept only the new public key.\n"
        f"PERMIT_PRIVATE_KEY={private}\nPERMIT_PUBLIC_KEY={public}"
    )


def new_password(c: Conn, now: datetime, user: str, by: str) -> str:
    """Whoever had the login could have made a pass, so a customer's passes end too."""
    lock_everyone(c)
    password = secrets.token_urlsafe(9)
    if not c.execute(
        "update users set password = %s where id = %s returning 1", (people.hash_password(password), user)
    ).fetchone():
        raise Problem("There is no login with this name.")
    c.execute("delete from sessions where user_id = %s", (user,))
    c.execute("delete from login_failures where user_id = %s", (user,))
    ended = c.execute(
        "update passes set state = 'revoked', note = 'The login was replaced.' where customer_id = %s and state <> 'revoked'",
        (user,),
    ).rowcount
    closed = _close_open(c, now, "customer_id", user, "The customer's login was replaced.")
    audit.write(c, now, by, "password replaced", user=user, passes_revoked=ended, open_payments_closed=closed)
    return (
        f"The sessions of {user} ended, {ended} passes were revoked, and {closed} open payments were closed. "
        f"Put this line in .env, in place of the old one:\nPASSWORD_{user.upper()}={password}"
    )


def new_bank_list(c: Conn, now: datetime, by: str) -> str:
    """Old entries keep their record under a number below zero, so the new list can use 1, 2, 3 again."""
    lock_everyone(c)
    leaving = c.execute("select id, amount_paise, bill_id from payments where state = 'SENDING' order by id").fetchall()
    if leaving:
        what = "; ".join(f"AP-{p['id']}, bill {p['bill_id']}, {rupees(p['amount_paise'])}" for p in leaving)
        raise Problem(
            f"Payments are still on their way, and the new list may never show them: {what}. Ask the bank about each one first."
        )
    kept = c.execute(
        "update bank_payments set seq = (select least(min(seq), 0) from bank_payments) - seq where seq > 0"
    ).rowcount
    audit.write(c, now, by, "new bank list accepted", old_entries=kept)
    return f"The watcher will read the bank's list from 1. {kept} old entries are kept. Any payment that no pass allows still stops everything."


def after_restore(c: Conn, now: datetime, by: str) -> str:
    """A backup does not know what happened after it: payments made, passes revoked, agents suspended."""
    stop(c, now, by, "A backup was restored.")
    ended = c.execute(
        "update passes set state = 'revoked', note = 'A backup was restored. Please create a new pass.' where state <> 'revoked'"
    ).rowcount
    closed = c.execute(
        "update payments set state = 'CLOSED', rule = '', reason = 'A backup was restored.', ended_at = %s where state in ('WAITING', 'READY')",
        (now,),
    ).rowcount
    c.execute("delete from sessions")
    row = c.execute(
        "select setval(pg_get_serial_sequence('payments', 'id'), (select coalesce(max(id), 0) from payments) + 1000000) as n"
    ).fetchone()
    audit.write(
        c,
        now,
        by,
        "backup restored",
        passes_revoked=ended,
        open_payments_closed=closed,
        next_payment=row and row["n"] + 1,
    )
    return (
        f"Everything is stopped. {ended} passes were revoked, {closed} open payments were closed, and everyone was logged out. "
        "New payment numbers start far above the lost ones. Go on with the next step in the runbook."
    )


COMMANDS: dict[str, tuple[Callable[..., str], int, int]] = {
    "report": (report, 0, 1),
    "new-agent-key": (new_agent_key, 2, 2),
    "new-permit-key": (new_permit_key, 1, 1),
    "new-password": (new_password, 2, 2),
    "new-bank-list": (new_bank_list, 1, 1),
    "after-restore": (after_restore, 1, 1),
}


def main(args: list[str], url: str) -> int:
    do, least, most = COMMANDS.get(args[0] if args else "", (None, 0, 0))
    if not do or not least <= len(args) - 1 <= most:
        print(__doc__)
        return 2
    try:
        with psycopg.connect(url, row_factory=dict_row) as c:
            print(do(c, datetime.now(UTC), *args[1:]))
    except Problem as e:
        print(f"Nothing was changed. {e}")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:], os.environ["DATABASE_ADMIN_URL"]))
