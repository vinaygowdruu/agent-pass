"""The decision, as a pure function: facts in, answer out. No database, no clock, no AI.

The gate runs it when the agent asks, and the payer runs it again just before the money moves.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from agent_pass.config import Limits

State = Literal["REFUSED", "WAITING", "READY"]
COUNTED = ("P03", "P04", "P05", "P06", "P08", "P09")  # refusals that count towards an automatic pause


@dataclass(frozen=True)
class Facts:
    now: datetime
    amount: int  # all amounts in paise
    running: bool = True
    agent_suspended: bool = False
    pass_state: str = "missing"  # active, paused, revoked or missing
    pass_ends: datetime | None = None
    per_payment: int = 0
    month: int = 0
    approval_above: int = 0
    bill_found: bool = False  # and it belongs to this customer
    payee: str = ""
    payee_on_pass: bool = False
    bill_paid: bool = False  # or another payment for it is open
    declined: bool = False  # the customer said no to this bill a short time ago
    bill_amount: int = 0
    last_amount: int = 0  # the payee's last bill, 0 if there was none
    first_day: bool = False
    day_total: int = 0  # already paid or on its way since this agent's first pass
    month_total: int = 0  # the same, for the last 30 days
    waiting: int = 0


@dataclass(frozen=True)
class Decision:
    state: State
    rule: str = ""
    reason: str = ""


def rupees(paise: int) -> str:
    whole, part = divmod(paise, 100)
    s = str(whole)
    head, tail = s[:-3], s[-3:]
    while len(head) > 2:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"₹{head + ',' if head else ''}{tail}" + (f".{part:02d}" if part else "")


def _no(rule: str, reason: str) -> Decision:
    return Decision("REFUSED", rule, reason)


def refusal(f: Facts, limits: Limits) -> Decision | None:
    """P02 to P06, and P09."""
    if not f.running:
        return _no("P00", "The bank has stopped all agent payments for now.")
    if f.agent_suspended:
        return _no("P02", "The bank has suspended this agent.")
    if f.pass_state != "active" or f.pass_ends is None:
        what = {"paused": "is paused", "revoked": "was revoked"}.get(f.pass_state, "does not exist for this agent")
        return _no("P02", f"The pass {what}.")
    if f.now >= f.pass_ends:
        return _no("P02", "The pass has ended.")
    if not f.bill_found:
        return _no("P04", "This customer has no bill with this number.")
    if not f.payee_on_pass:
        return _no("P03", f"{f.payee} is not on this pass.")
    if f.bill_paid:
        return _no("P04", "This bill is already paid, or a payment for it is open.")
    if f.declined:
        return _no(
            "P09", f"The customer declined this bill. It cannot be asked for again for {limits.declined_hours} hours."
        )
    if f.amount != f.bill_amount:
        return _no("P04", f"The bill is for {rupees(f.bill_amount)}, not {rupees(f.amount)}.")
    if f.amount > f.per_payment:
        return _no("P05", f"The pass allows at most {rupees(f.per_payment)} in one payment.")
    if f.first_day and f.day_total + f.amount > limits.first_day_paise:
        return _no("P06", f"A new agent can pay at most {rupees(limits.first_day_paise)} in its first 24 hours.")
    if f.month_total + f.amount > f.month:
        return _no("P06", f"The pass allows at most {rupees(f.month)} in 30 days.")
    return None


def question(f: Facts, limits: Limits) -> Decision | None:
    """P07: does the customer have to say yes first?"""
    if f.amount > f.approval_above:
        return Decision("WAITING", "P07", f"Above the approval level of {rupees(f.approval_above)}.")
    if f.last_amount and f.amount > limits.unusual_times * f.last_amount:
        return Decision("WAITING", "P07", f"Unusually high. The last bill was {rupees(f.last_amount)}.")
    return None


def decide(f: Facts, limits: Limits) -> Decision:
    no = refusal(f, limits)
    if no:
        return no
    ask = question(f, limits)
    if ask and f.waiting >= limits.waiting_most:
        return _no("P08", f"{limits.waiting_most} payments are already waiting for the customer.")
    return ask or Decision("READY")
