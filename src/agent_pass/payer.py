"""The only part that can make a permit. Nothing can call it: it looks for work in the database.

It does not believe the gate. It checks the agent's own signature, the pass, the approval and a fresh bill again.
"""

import logging
import os
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx2 as httpx
from pydantic import ValidationError

from agent_pass import audit, signing
from agent_pass.asks import PATH, PaymentAsk, facts
from agent_pass.billers import UNREACHABLE, BadRecord, Bill, Biller, BillerLink
from agent_pass.config import load_limits
from agent_pass.db import Conn, Row, Store, alert, lock_customer, open_pool, running
from agent_pass.rules import question, refusal

log = logging.getLogger("agent_pass.payer")


def signed_ask(p: Row, public_key: bytes) -> PaymentAsk | None:
    """What the agent really signed, or None if the saved row does not match it."""
    body = bytes(p["req_body"])
    if p["req_path"] != PATH or not signing.valid(
        public_key, p["req_signature"], "POST", PATH, p["req_time"], p["req_nonce"], body
    ):
        return None
    try:
        ask = PaymentAsk.model_validate_json(body)
    except ValidationError:
        return None
    same = (ask.pass_id, ask.bill_id, ask.amount_paise, ask.reference) == (
        p["pass_id"], p["bill_id"], p["amount_paise"], p["reference"],
    )  # fmt: skip
    return ask if same else None


class BankLink:
    def __init__(self, url: str, client: Any = None) -> None:
        self._http = client or httpx.Client(base_url=url, timeout=10)

    def pay(self, permit: str) -> int:
        """The bank's HTTP status, or 0 when there was no answer."""
        try:
            return int(self._http.post("/bank/payments", json={"permit": permit}).status_code)
        except httpx.HTTPError:
            return 0


@dataclass(frozen=True)
class Order:
    payment: Row
    permit: str


class Payer:
    def __init__(self, store: Store, billers: BillerLink, bank: BankLink, permit_key: str, receipt_key: str) -> None:
        self.store, self.billers, self.bank = store, billers, bank
        self._permit_key, self._receipt_key = permit_key, receipt_key

    # ------------------------------------------------------------ paying
    def pay_one(self) -> bool:
        with self.store.pool.connection() as c:
            if not self._bank_is_watched(c):
                return False
            ready = c.execute("select id, bill_id from payments where state = 'READY' order by id limit 20").fetchall()
        if not ready:
            return False
        billers = self.billers.billers()  # this and the bill are read before any lock is taken
        unread: Exception | None = None
        for p in ready:
            try:
                bill = self.billers.bill(p["bill_id"])
            except BadRecord:
                bill = None  # an unusable bill is closed
            except UNREACHABLE as e:
                unread = e  # the biller may answer later, so go on with the next payment
                continue
            order = self._claim(p["id"], bill, billers)
            if order:
                self._record(order.payment, self.bank.pay(order.permit))
            return True
        assert unread
        raise unread

    def _bank_is_watched(self, c: Conn) -> bool:
        beat = c.execute("select * from heartbeats where name = 'bank'").fetchone()
        most = timedelta(seconds=self.store.limits.bank_check_max_age_seconds)
        return bool(running(c)["running"] and beat and beat["good"] and self.store.clock() - beat["at"] <= most)

    def _claim(self, payment_id: int, bill: Bill | None, billers: dict[str, Biller]) -> Order | None:
        """Check everything, then save the permit before using it. A pass revoked first always wins."""
        s = self.store
        with s.pool.connection() as c:
            p = c.execute("select * from payments where id = %s", (payment_id,)).fetchone()
            assert p
            the_pass = c.execute("select * from passes where id = %s", (p["pass_id"],)).fetchone()
            lock_customer(c, the_pass["customer_id"] if the_pass else "")
            now = s.clock()
            if not self._bank_is_watched(c):
                return None
            p = c.execute(
                "select * from payments where id = %s and state = 'READY' for update", (payment_id,)
            ).fetchone()
            if not p:
                return None  # closed while this waited
            the_pass = c.execute("select * from passes where id = %s", (p["pass_id"],)).fetchone()
            why = self._problem(c, p, the_pass, bill)
            biller = billers.get(bill.biller) if bill else None
            if why or not bill or not biller:
                self._close(c, p, *(why or ("P03", "The biller is not registered.")))
                return None
            permit_id = secrets.token_hex(16)
            expires = now + timedelta(seconds=s.limits.permit_seconds)
            c.execute("insert into permits values (%s, %s, %s, %s)", (permit_id, p["id"], now, expires))
            c.execute(
                "update payments set state = 'SENDING', tries = tries + 1, sent_at = coalesce(sent_at, %s) where id = %s",
                (now, p["id"]),
            )
            audit.write(c, now, "payer", "permit made", payment=p["id"], permit=permit_id, attempt=p["tries"] + 1)
            content = {
                "id": permit_id, "payment": f"AP-{p['id']}", "bill": bill.id, "account": biller.account, "ifsc": biller.ifsc,
                "amount_paise": bill.amount_paise, "expires": int(expires.timestamp()),
            }  # fmt: skip
        return Order(p, signing.seal(self._permit_key, "permit", content))

    def _problem(self, c: Conn, p: Row, the_pass: Row | None, bill: Bill | None) -> tuple[str, str] | None:
        s, now = self.store, self.store.clock()
        agent = c.execute("select * from agents where id = %s", (p["agent_id"],)).fetchone()
        if (
            not agent
            or not the_pass
            or not signed_ask(p, bytes(agent["public_key"]))
            or p["customer_id"] != the_pass["customer_id"]
        ):
            alert(
                c,
                now,
                "critical",
                f"Payment {p['id']} does not match what the agent signed. The gate may be broken into.",
                p["id"],
            )
            return "P01", "The saved request does not match the agent's signature."
        oldest = timedelta(
            hours=s.limits.waiting_hours, seconds=s.limits.request_max_age_seconds, minutes=s.limits.approval_minutes
        )
        if p["tries"] == 0 and now.timestamp() - int(p["req_time"]) > oldest.total_seconds():
            return "P01", "The request is too old."
        f = facts(c, now, s.limits, p["agent_id"], the_pass, p["amount_paise"], bill, paying=p["id"])
        if bill and p["biller_id"] != bill.biller:
            return "P03", "The saved payee is not the one on the bill."
        no = refusal(f, s.limits)
        if no:
            return no.rule, no.reason
        if question(f, s.limits):
            a = c.execute("select * from approvals where payment_id = %s", (p["id"],)).fetchone()
            shown = a and (a["bill_id"], a["amount_paise"], a["user_id"]) == (
                p["bill_id"],
                p["amount_paise"],
                the_pass["customer_id"],
            )
            if not a or not shown or a["biller_id"] != (bill.biller if bill else None):
                return "P07", "The customer has not approved this payment."
            if p["tries"] == 0 and now - a["at"] > timedelta(minutes=s.limits.approval_minutes):
                return "P07", f"The approval was not used within {s.limits.approval_minutes} minutes."
        return None

    def _close(self, c: Conn, p: Row, rule: str, reason: str, state: str = "CLOSED") -> None:
        now = self.store.clock()
        c.execute(
            "update payments set state = %s, rule = %s, reason = %s, ended_at = %s where id = %s",
            (state, rule, reason, now, p["id"]),
        )
        audit.write(c, now, "payer", state.lower(), payment=p["id"], rule=rule, reason=reason)

    def _record(self, p: Row, status: int) -> None:
        """The bank's answer is only noted. The bank's own list decides whether the money moved."""
        now = self.store.clock()
        with self.store.pool.connection() as c:
            if 400 <= status < 500 and status not in (408, 429):
                c.execute("update payments set bank_refused = true where id = %s", (p["id"],))
            audit.write(
                c, now, "payer", "bank answered" if status else "bank did not answer", payment=p["id"], status=status
            )

    # ------------------------------------------------------------ settling
    def settle(self) -> int:
        """PAID when the bank lists it. Not paid when a list read after the permit ended does not show it."""
        s, done = self.store, 0
        with s.pool.connection() as c:
            now = s.clock()
            for p in c.execute(
                """select p.* from payments p join bank_payments b on b.payment_id = p.id where p.state = 'SENDING' limit 100 for update of p"""
            ).fetchall():
                self._close(c, p, "", "", "PAID")
                done += 1
            beat = c.execute("select * from heartbeats where name = 'bank'").fetchone()
            if beat and beat["good"]:
                surely = beat["at"] - timedelta(seconds=s.limits.permit_grace_seconds)
                for p in c.execute(
                    """select p.* from payments p where p.state = 'SENDING'
                         and not exists (select 1 from bank_payments b where b.bank_ref = 'AP-' || p.id)
                         and (select max(expires_at) from permits where payment_id = p.id) < %s limit 100 for update""",
                    (surely,),
                ).fetchall():
                    done += 1
                    if p["bank_refused"] or p["tries"] >= s.limits.permit_tries:
                        why = (
                            "The bank refused the payment."
                            if p["bank_refused"]
                            else f"The bank did not pay after {p['tries']} tries."
                        )
                        self._close(c, p, "", f"{why} No money moved.", "FAILED")
                        alert(c, now, "warning", f"Payment {p['id']} failed. {why} No money moved.", p["id"])
                    else:
                        c.execute("update payments set state = 'READY' where id = %s", (p["id"],))
                        audit.write(c, now, "payer", "not paid, will try again", payment=p["id"])
        return done

    def expire(self) -> None:
        s = self.store
        with s.pool.connection() as c:
            before = s.clock() - timedelta(hours=s.limits.waiting_hours)
            for p in c.execute(
                "select * from payments where state = 'WAITING' and requested_at < %s for update skip locked", (before,)
            ).fetchall():
                self._close(c, p, "P07", f"The customer did not answer within {s.limits.waiting_hours} hours.")

    # ------------------------------------------------------------ receipts
    def write_receipts(self) -> int:
        s = self.store
        with s.pool.connection() as c:
            now = s.clock()
            rows = c.execute(
                """select p.*, a.name as agent, b.name as payee, ap.user_id as approved_by, ap.at as approved_at
                   from payments p join agents a on a.id = p.agent_id left join billers b on b.id = p.biller_id
                   left join approvals ap on ap.payment_id = p.id 
                   where p.state in ('PAID','REFUSED','CLOSED','FAILED') and not p.has_receipt order by p.id limit 100"""
            ).fetchall()
            for p in rows:
                sealed = signing.seal(self._receipt_key, "receipt", {
                    "payment": f"AP-{p['id']}", "result": p["state"], "rule": p["rule"], "reason": p["reason"],
                    "agent": p["agent"], "agent_id": p["agent_id"], "reference": p["reference"], "pass": p["pass_id"],
                    "customer": p["customer_id"], "bill": p["bill_id"], "payee": p["payee"], "amount_paise": p["amount_paise"],
                    "approved_by": p["approved_by"], "approved_at": p["approved_at"] and p["approved_at"].isoformat(),
                    "asked_at": p["requested_at"].isoformat(), "ended_at": p["ended_at"] and p["ended_at"].isoformat(),
                })  # fmt: skip
                c.execute("insert into receipts values (%s, %s, %s)", (p["id"], sealed, now))
                c.execute("update payments set has_receipt = true where id = %s", (p["id"],))
        return len(rows)

    # ------------------------------------------------------------ running
    def beat(self, good: bool = True, note: str = "") -> None:
        with self.store.pool.connection() as c:
            c.execute(
                "insert into heartbeats values ('payer', %s, %s, %s) on conflict (name) do update set at = excluded.at, good = excluded.good, note = excluded.note",
                (self.store.clock(), good, note),
            )

    def round(self) -> bool:
        busy = bool(self.settle())
        self.expire()
        try:
            busy = self.pay_one() or busy
            self.beat()
        except UNREACHABLE:
            self.beat(False, "The billers' records cannot be read, so nothing is paid.")
        return bool(self.write_receipts()) or busy

    def run(self) -> None:  # pragma: no cover - the loop around tested parts
        while True:
            busy = False
            try:
                busy = self.round()
            except Exception as e:  # noqa: BLE001 - keep going; no money leaves without a saved permit
                log.error("round failed: %s", type(e).__name__)
                time.sleep(2)
            time.sleep(0.02 if busy else 0.3)


def main() -> None:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    env = os.environ
    Payer(
        Store(open_pool(env["DATABASE_URL"], 4), load_limits()),
        BillerLink(env["OUTSIDE_URL"], env["BILLER_KEY"]),
        BankLink(env["OUTSIDE_URL"]),
        env["PERMIT_PRIVATE_KEY"],
        env["RECEIPT_PRIVATE_KEY"],
    ).run()


if __name__ == "__main__":
    main()
