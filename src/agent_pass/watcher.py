"""Reads what the bank really paid and compares it with what agents signed. It holds a read-only key."""

import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx

from agent_pass import audit
from agent_pass.billers import MOST, UNREACHABLE, BadRecord, Bill, Biller, BillerLink, clean
from agent_pass.config import load_limits
from agent_pass.db import Conn, Store, alert, lock_everyone, open_pool, stop
from agent_pass.payer import signed_ask
from agent_pass.rules import Facts, question, rupees

log = logging.getLogger("agent_pass.watcher")
OUR_REF = re.compile("AP-([0-9]{1,18})")
COPY = "outside copy of the log started"


class BankList:
    def __init__(self, url: str, key: str, client: Any = None) -> None:
        self._http = client or httpx.Client(base_url=url, timeout=10)
        self._auth = {"Authorization": f"Bearer {key}"}

    def after(self, seq: int) -> list[Any]:
        r = self._http.get("/bank/payments", params={"after": seq}, headers=self._auth)
        r.raise_for_status()
        made = r.json()
        if not isinstance(made, list):
            raise ValueError("the bank's list is not a list")
        return made


class Watcher:
    def __init__(self, store: Store, bank: BankList, billers: BillerLink, head_file: Path) -> None:
        self.store, self.bank, self.billers, self.head_file = store, bank, billers, head_file
        self.full_check: datetime | None = None
        self.noted = False

    # ------------------------------------------------------------ the bank's list
    def look(self) -> int:
        """Raises if the list or the billers cannot be read. Then the payer stops paying."""
        s, began = self.store, self.store.clock()
        with s.pool.connection() as c:
            last = c.execute(
                "select seq, bank_ref from bank_payments where seq > 0 order by seq desc limit 1"
            ).fetchone()
        # Ask for the last one again too. If it is gone, the list was reset and new entries could be missed.
        made = self.bank.after(last["seq"] - 1 if last else 0)
        if last:
            first = made[0] if made else None
            if not isinstance(first, dict) or (first.get("seq"), clean(first.get("ref"))) != (
                last["seq"],
                last["bank_ref"],
            ):
                with s.pool.connection() as c:
                    stop(
                        c,
                        began,
                        "watcher",
                        f"The bank's list no longer shows payment {last['seq']}, which it showed before.",
                    )
                return 0
            made = made[1:]
        billers = self.billers.billers() if made else {}
        for raw in made:
            if not self._match(raw, billers):
                return 0
        if len(made) < 499:  # everything the bank had when this began has now been read
            self.beat("bank", True, "", began)
        return len(made)

    def _match(self, raw: Any, billers: dict[str, Biller]) -> bool:
        s, now = self.store, self.store.clock()
        bill = self._bill(raw)
        seq = raw.get("seq") if isinstance(raw, dict) else None
        with s.pool.connection() as c:
            if type(seq) is not int or not 0 < seq < 2**63:
                stop(c, now, "watcher", "The bank's list has an entry that cannot be read. Ask the bank.")
                return False
            ref, account = clean(raw.get("ref"), 40), clean(raw.get("account"), 40)
            amount = raw.get("amount_paise")
            amount = amount if type(amount) is int and 0 < amount <= MOST else 0
            payment_id = self._allowed(c, ref, account, clean(raw.get("ifsc"), 20), bill, amount, billers)
            c.execute(
                "insert into bank_payments (seq, bank_ref, account_ending, amount_paise, payment_id, seen_at, bill) values (%s, %s, %s, %s, %s, %s, %s)",
                (seq, ref, account[-4:], amount, payment_id, now, clean(raw.get("bill") or "", 40)),
            )
            if payment_id is None:
                lock_everyone(c)  # before anything else, or a busy gate and this stop could block each other
                what = f"The bank paid {rupees(amount)} to an account ending {account[-4:]}, which no pass allows."
                alert(c, now, "critical", what)
                audit.write(
                    c, now, "watcher", "unknown payment", seq=seq, amount_paise=amount, account_ending=account[-4:]
                )
                stop(c, now, "watcher", "The bank made a payment that no pass allows. The permit key may be stolen.")
            else:
                audit.write(c, now, "watcher", "matched", payment=payment_id)
        return True

    def _bill(self, raw: Any) -> Bill | None:
        bill_id = raw.get("bill") if isinstance(raw, dict) else None
        if not isinstance(bill_id, str) or not re.fullmatch("[A-Za-z0-9-]{1,40}", bill_id):
            return None
        try:
            return self.billers.bill(bill_id)
        except BadRecord:
            return None

    def _allowed(
        self, c: Conn, ref: str, account: str, ifsc: str, bill: Bill | None, amount: int, billers: dict[str, Biller]
    ) -> int | None:
        """The payment, if the agent signed for this bill and amount, the pass and the customer allow it, a permit
        exists, and the biller's own account was paid. The payer is not believed about any of it."""
        m = OUR_REF.fullmatch(ref)
        if not m or not bill:
            return None
        p = c.execute(
            """select p.*, a.public_key, s.approval_above_paise, s.customer_id as owner,
                 exists (select 1 from pass_payees where pass_id = s.id and biller_id = %s) as payee_ok,
                 exists (select 1 from approvals x where x.payment_id = p.id and x.bill_id = p.bill_id
                           and x.amount_paise = p.amount_paise and x.user_id = s.customer_id) as approved
               from payments p join agents a on a.id = p.agent_id join passes s on s.id = p.pass_id and s.agent_id = p.agent_id
               where p.id = %s and p.state = 'SENDING' and exists (select 1 from permits where payment_id = p.id)
                 and not exists (select 1 from bank_payments where payment_id = p.id)""",
            (bill.biller, int(m[1])),
        ).fetchone()
        biller = billers.get(bill.biller)
        if not p or not biller or not signed_ask(p, bytes(p["public_key"])):
            return None
        asked = question(
            Facts(self.store.clock(), amount, approval_above=p["approval_above_paise"], last_amount=bill.last_paise),
            self.store.limits,
        )
        right = (
            (p["bill_id"], p["amount_paise"], p["owner"]) == (bill.id, amount, bill.customer)
            and (biller.account, biller.ifsc) == (account, ifsc)
            and p["payee_ok"]
            and (p["approved"] or not asked)
        )
        return int(m[1]) if right else None

    # ------------------------------------------------------------ the log's outside copy
    def check_log(self, full: bool | None = None) -> str | None:
        """Compare the log with the copy of its last hash kept outside the database, then save the new one."""
        s, now = self.store, self.store.clock()
        if full is None:
            full = self.full_check is None or now - self.full_check >= timedelta(hours=1)
        with s.pool.connection() as c:
            known, problem = self._saved(c)
            last = known
            if not problem:
                try:
                    problem, last = audit.read(c, known, full)
                except (ValueError, OverflowError):
                    problem = "a row cannot be read"
            if problem:
                stop(c, now, "watcher", f"The audit log cannot be trusted: {problem}.")
                return problem
        if full:
            self.full_check = now
        if last and last[0]:
            self._save(*last)
            if not self.noted:  # the log itself must say that a copy exists, or a missing one looks like a first start
                with s.pool.connection() as c:
                    if not c.execute("select 1 from audit_log where action = %s limit 1", (COPY,)).fetchone():
                        audit.write(c, now, "watcher", COPY)
                self.noted = True
        return None

    def new_copy(self) -> str:
        """For the operator, once a person knows why the old copy is wrong. Never hides a change inside the log."""
        with self.store.pool.connection() as c:
            problem, last = audit.read(c)
            if problem:
                return f"Nothing was changed. The log itself is damaged: {problem}. See part C of the runbook."
            audit.write(c, self.store.clock(), "operator", "new outside copy of the log")
        self._save(*last)
        return f"A new copy was started at row {last[0]}."

    def _saved(self, c: Conn) -> tuple[tuple[int, bytes] | None, str | None]:
        try:
            n, digest = self.head_file.read_text().split()
            return (int(n), bytes.fromhex(digest)), None
        except FileNotFoundError:
            began = c.execute("select 1 from audit_log where action = %s limit 1", (COPY,)).fetchone()
            return None, "its outside copy is missing" if began else None
        except ValueError:
            return None, "its outside copy cannot be read"

    def _save(self, n: int, digest: bytes) -> None:
        self.head_file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.head_file.with_suffix(".new")
        temp.write_text(f"{n} {digest.hex()}")
        temp.replace(self.head_file)

    # ------------------------------------------------------------ running
    def beat(self, name: str, good: bool, note: str = "", at: datetime | None = None) -> None:
        with self.store.pool.connection() as c:
            c.execute(
                "insert into heartbeats values (%s, %s, %s, %s) on conflict (name) do update set at = excluded.at, good = excluded.good, note = excluded.note",
                (name, at or self.store.clock(), good, note),
            )

    def round(self) -> bool:
        try:
            return bool(self.look())
        except (*UNREACHABLE, ValueError) as e:
            self.beat("bank", False, f"The bank's list cannot be checked ({type(e).__name__}), so nothing is paid.")
            return False

    def run(self) -> None:  # pragma: no cover - the loop around tested parts
        slow: datetime | None = None
        while True:
            busy = False
            try:
                busy = self.round()
                now = self.store.clock()
                if slow is None or now - slow > timedelta(seconds=30):
                    slow = now
                    problem = self.check_log()
                    self.beat("log", problem is None, problem or "")
            except Exception as e:  # noqa: BLE001
                log.error("round failed: %s", type(e).__name__)
                time.sleep(2)
            time.sleep(0.02 if busy else 0.4)


def main() -> None:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    env = os.environ
    watcher = Watcher(
        Store(open_pool(env["DATABASE_URL"], 4), load_limits()),
        BankList(env["OUTSIDE_URL"], env["BANK_READ_KEY"]),
        BillerLink(env["OUTSIDE_URL"], env["BILLER_KEY"]),
        Path(env.get("LOG_HEAD_FILE", "log-head/head.txt")),
    )
    if sys.argv[1:] == ["new-log-copy"]:
        print(watcher.new_copy())
    else:
        watcher.run()


if __name__ == "__main__":
    main()
