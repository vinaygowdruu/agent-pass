"""What the customer and the bank's analyst can do. The agent has no login here."""

import secrets
from datetime import timedelta
from typing import Any

from agent_pass import audit
from agent_pass.billers import BillerLink
from agent_pass.db import Conn, Refused, Row, Store, lock_customer, lock_everyone, running, stop
from agent_pass.rules import rupees

OPEN = "('WAITING','READY')"


def only(user: Row, role: str) -> None:
    if user["role"] != role:
        raise Refused(403, f"Only {'a customer' if role == 'customer' else 'an analyst'} can do this.")


class Console:
    def __init__(self, store: Store, billers: BillerLink | None = None) -> None:
        self.store, self.billers = store, billers

    # ------------------------------------------------------------ customer
    def create_pass(
        self, user: Row, agent_id: str, payees: list[str], per_payment: int, month: int, approval_above: int, days: int
    ) -> str:
        """A new pass replaces the old one for the same agent. Limits already used still count."""
        only(user, "customer")
        s, now, most = self.store, self.store.clock(), self.store.limits
        for value, top, what in (
            (per_payment, most.max_payment_paise, "one payment"),
            (month, most.max_month_paise, "30 days"),
            (approval_above, most.max_approval_above_paise, "payments without asking you"),
        ):
            if value > top:
                raise Refused(422, f"The bank allows at most {rupees(top)} for {what}.")
        if per_payment > month:
            raise Refused(422, "The limit for one payment cannot be above the limit for 30 days.")
        if not 1 <= days <= most.max_pass_days:
            raise Refused(422, f"A pass can last 1 to {most.max_pass_days} days.")
        if not payees:
            raise Refused(422, "Choose at least one payee.")
        with s.pool.connection() as c:
            lock_customer(c, user["id"])
            agent = c.execute("select * from agents where id = %s", (agent_id,)).fetchone()
            if not agent or agent["suspended"]:
                raise Refused(422, "This agent is not available.")
            known = {r["id"] for r in c.execute("select id from billers")}
            if not set(payees) <= known:
                raise Refused(422, "A payee is not a registered biller.")
            old = c.execute(
                "select * from passes where customer_id = %s and agent_id = %s and state <> 'revoked'",
                (user["id"], agent_id),
            ).fetchone()
            if old:
                self._end(c, old, user["id"], "revoked", "Replaced by a new pass.")
            pass_id = f"PASS-{secrets.token_hex(5).upper()}"
            c.execute(
                """insert into passes (id, customer_id, agent_id, per_payment_paise, month_paise, approval_above_paise, created_at, ends_at)
                   values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (pass_id, user["id"], agent_id, per_payment, month, approval_above, now, now + timedelta(days=days)),
            )
            for p in sorted(set(payees)):
                c.execute("insert into pass_payees values (%s, %s)", (pass_id, p))
            audit.write(
                c, now, user["id"], "created a pass", pass_id=pass_id, agent=agent_id, payees=sorted(set(payees)),
                per_payment=per_payment, month=month, approval_above=approval_above, days=days,
            )  # fmt: skip
        return pass_id

    def _mine(self, c: Conn, user: Row, pass_id: str) -> Row:
        only(user, "customer")
        lock_customer(c, user["id"])
        p = c.execute("select * from passes where id = %s and customer_id = %s", (pass_id, user["id"])).fetchone()
        if not p:
            raise Refused(404, "You have no pass with this number.")
        return p

    def _end(self, c: Conn, p: Row, who: str, state: str, note: str) -> int:
        """Pause or revoke. Returns how many payments had already left."""
        now = self.store.clock()
        c.execute("update passes set state = %s, note = %s where id = %s", (state, note, p["id"]))
        c.execute(
            f"update payments set state = 'CLOSED', rule = '', reason = %s, ended_at = %s where pass_id = %s and state in {OPEN}",  # noqa: S608
            (f"The pass was {state} before the payment left.", now, p["id"]),
        )
        gone = c.execute(
            "select count(*) as n from payments where pass_id = %s and state = 'SENDING'", (p["id"],)
        ).fetchone()
        audit.write(c, now, who, f"{state} a pass", pass_id=p["id"])
        return int(gone["n"]) if gone else 0

    def pause(self, user: Row, pass_id: str) -> int:
        return self._change(user, pass_id, "paused", ("active",))

    def revoke(self, user: Row, pass_id: str) -> int:
        """When this returns, no new permit can be made for the pass."""
        return self._change(user, pass_id, "revoked", ("active", "paused"))

    def _change(self, user: Row, pass_id: str, state: str, allowed: tuple[str, ...]) -> int:
        with self.store.pool.connection() as c:
            p = self._mine(c, user, pass_id)
            if p["state"] not in allowed:
                raise Refused(409, f"This pass is already {p['state']}.")
            return self._end(c, p, user["id"], state, f"{state.capitalize()} by you.")

    def resume(self, user: Row, pass_id: str) -> None:
        with self.store.pool.connection() as c:
            p, now = self._mine(c, user, pass_id), self.store.clock()
            if p["state"] != "paused":
                raise Refused(409, "Only a paused pass can be resumed.")
            c.execute("update passes set state = 'active', note = '', resumed_at = %s where id = %s", (now, pass_id))
            audit.write(c, now, user["id"], "resumed a pass", pass_id=pass_id)

    def answer(self, user: Row, payment_id: int, yes: bool, bill_id: str, amount_paise: int) -> None:
        """The screen sends back the bill and amount it showed, so the approval covers exactly that."""
        only(user, "customer")
        s, now = self.store, self.store.clock()
        with s.pool.connection() as c:
            lock_customer(c, user["id"])
            p = c.execute(
                """select p.*, s.state as pass_state from payments p join passes s on s.id = p.pass_id
                   where p.id = %s and s.customer_id = %s""",
                (payment_id, user["id"]),
            ).fetchone()
            if not p:
                raise Refused(404, "You have no payment with this number.")
            if p["state"] != "WAITING" or now - p["requested_at"] > timedelta(hours=s.limits.waiting_hours):
                raise Refused(409, "This payment is no longer waiting.")
            if (p["bill_id"], p["amount_paise"]) != (bill_id, amount_paise):
                raise Refused(409, "The payment is not the one you were shown. Look again.")
            if yes and p["pass_state"] != "active":
                raise Refused(409, "The pass is paused. Resume it first.")
            if yes:
                c.execute(
                    "insert into approvals values (%s, %s, %s, %s, %s, %s)",
                    (payment_id, p["bill_id"], p["biller_id"], p["amount_paise"], user["id"], now),
                )
                c.execute(
                    "update payments set state = 'READY', reason = 'You approved it.' where id = %s", (payment_id,)
                )
            else:
                c.execute(
                    "update payments set state = 'CLOSED', rule = 'P09', reason = 'The customer declined.', ended_at = %s where id = %s",
                    (now, payment_id),
                )
            audit.write(
                c,
                now,
                user["id"],
                "approved" if yes else "declined",
                payment=payment_id,
                bill=bill_id,
                amount_paise=amount_paise,
            )

    # ------------------------------------------------------------ analyst
    def suspend(self, user: Row, agent_id: str) -> None:
        only(user, "analyst")
        now = self.store.clock()
        with self.store.pool.connection() as c:
            lock_everyone(c)
            if not c.execute(
                "update agents set suspended = true where id = %s and not suspended returning 1", (agent_id,)
            ).fetchone():
                raise Refused(409, "This agent is unknown or already suspended.")
            c.execute(
                f"update payments set state = 'CLOSED', rule = '', reason = 'The bank suspended the agent.', ended_at = %s where agent_id = %s and state in {OPEN}",  # noqa: S608
                (now, agent_id),
            )
            audit.write(c, now, user["id"], "suspended an agent", agent=agent_id)

    def restore(self, user: Row, agent_id: str) -> None:
        only(user, "analyst")
        with self.store.pool.connection() as c:
            lock_everyone(c)
            if not c.execute(
                "update agents set suspended = false where id = %s and suspended returning 1", (agent_id,)
            ).fetchone():
                raise Refused(409, "This agent is not suspended.")
            audit.write(c, self.store.clock(), user["id"], "restored an agent", agent=agent_id)

    def stop(self, user: Row) -> None:
        only(user, "analyst")
        with self.store.pool.connection() as c:
            stop(c, self.store.clock(), user["id"], f"Stopped by {user['name']}.")

    def restart(self, user: Row) -> None:
        only(user, "analyst")
        now = self.store.clock()
        with self.store.pool.connection() as c:
            lock_everyone(c)
            if c.execute(
                "update system_state set running = true, reason = %s, since = %s where not running returning 1",
                (f"Restarted by {user['name']}.", now),
            ).fetchone():
                audit.write(c, now, user["id"], "restarted")

    # ------------------------------------------------------------ screens
    def view(self, user: Row) -> dict[str, Any]:
        with self.store.pool.connection() as c:
            state, now = running(c), self.store.clock()
            beats = {r["name"]: r for r in c.execute("select * from heartbeats")}
            warning = ""
            for name, what in (
                ("bank", "The part that checks the bank"),
                ("payer", "The part that pays"),
                ("log", "The audit log check"),
            ):
                b = beats.get(name)
                if not b or now - b["at"] > timedelta(minutes=2):
                    warning = warning or f"{what} is not running. No payment will leave."
                elif not b["good"]:
                    warning = warning or b["note"]
            both = {
                "user": user,
                "running": state["running"],
                "reason": state["reason"],
                "since": state["since"],
                "warning": warning,
            }
            return {**both, **(self._customer(c, user) if user["role"] == "customer" else self._analyst(c))}

    def _customer(self, c: Conn, user: Row) -> dict[str, Any]:
        now, most = self.store.clock(), self.store.limits
        passes = c.execute(
            """select s.*, a.name as agent, a.suspended,
                 (select json_agg(b.name order by b.name) from pass_payees join billers b on b.id = biller_id where pass_id = s.id) as payees,
                 (select coalesce(sum(amount_paise), 0)::bigint from payments p where p.customer_id = s.customer_id and p.agent_id = s.agent_id
                    and p.state in ('WAITING','READY','SENDING','PAID') and coalesce(p.sent_at, p.requested_at) > %s) as used
               from passes s join agents a on a.id = s.agent_id where customer_id = %s and s.state <> 'revoked' order by s.created_at desc""",
            (now - timedelta(days=30), user["id"]),
        ).fetchall()
        columns = """select p.id, p.bill_id, p.amount_paise, p.state, p.rule, p.reason, p.requested_at, p.ended_at, coalesce(b.name, 'Unknown payee') as payee,
                       a.name as agent, r.sealed as receipt from payments p join agents a on a.id = p.agent_id
                       left join billers b on b.id = p.biller_id left join receipts r on r.payment_id = p.id where p.customer_id = %s"""
        waiting = c.execute(
            columns + " and p.state = 'WAITING' and p.requested_at > %s order by p.id",
            (user["id"], now - timedelta(hours=most.waiting_hours)),
        ).fetchall()
        return {
            "passes": [{**p, "ended": now >= p["ends_at"]} for p in passes],
            "waiting": waiting,
            "history": c.execute(columns + " and p.state <> 'WAITING' order by p.id desc limit 40", (user["id"],)).fetchall(),
            "agents": c.execute("select id, name from agents where not suspended order by name").fetchall(),
            "billers": c.execute("select id, name from billers order by name").fetchall(),
            "most": {
                "per_payment": most.max_payment_paise, "month": most.max_month_paise,
                "approval_above": most.max_approval_above_paise, "days": most.max_pass_days, "first_day": most.first_day_paise,
            },
        }  # fmt: skip

    def _analyst(self, c: Conn) -> dict[str, Any]:
        now = self.store.clock()
        return {
            "agents": c.execute(
                """select a.id, a.name, a.suspended, count(p.id) filter (where p.state = 'PAID') as paid,
                     count(p.id) filter (where p.state = 'REFUSED') as refused,
                     (select count(*) from passes where agent_id = a.id and state = 'active') as active,
                     (select count(*) from passes where agent_id = a.id and state = 'paused') as paused
                   from agents a left join payments p on p.agent_id = a.id and p.requested_at > %s group by a.id order by a.name""",
                (now - timedelta(hours=24),),
            ).fetchall(),
            "alerts": c.execute("select id, at, level, message from alerts order by id desc limit 50").fetchall(),
            "refusals": c.execute(
                """select p.id, p.requested_at, p.bill_id, p.amount_paise, p.rule, p.reason, a.name as agent from payments p
                   join agents a on a.id = p.agent_id where p.state = 'REFUSED' order by p.id desc limit 30"""
            ).fetchall(),
        }
