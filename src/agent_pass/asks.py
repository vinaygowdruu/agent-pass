"""What an agent may send, and the facts needed to judge it. Used by the gate and again by the payer."""

from datetime import datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from agent_pass.billers import Bill
from agent_pass.config import Limits
from agent_pass.db import Conn, Row, running
from agent_pass.rules import Facts

PATH = "/v1/payments"
Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,40}$")]
Reference = Annotated[str, Field(pattern=r"^[A-Za-z0-9-]{1,64}$")]
Paise = Annotated[int, Field(gt=0, le=10**13, strict=True)]


class PaymentAsk(BaseModel):
    """No account number and no payee: those come from the biller. Any extra field is an error."""

    model_config = ConfigDict(extra="forbid")
    pass_id: Id
    bill_id: Id
    amount_paise: Paise
    reference: Reference


def facts(
    c: Conn,
    now: datetime,
    limits: Limits,
    agent_id: str,
    the_pass: Row | None,
    amount: int,
    bill: Bill | None,
    paying: int | None = None,
) -> Facts:
    """`paying` is set by the payer: the payment it is about to send.

    The gate counts everything open or paid. The payer counts only what it sent itself, by its own times, so a
    gate that has been taken over cannot hide money from the limits.
    """
    agent = c.execute("select suspended from agents where id = %s", (agent_id,)).fetchone()
    base = {
        "now": now,
        "amount": amount,
        "running": running(c)["running"],
        "agent_suspended": not agent or agent["suspended"],
    }
    if not the_pass or the_pass["agent_id"] != agent_id:
        return Facts(**base)
    customer = the_pass["customer_id"]
    began = c.execute(
        "select min(created_at) as at from passes where customer_id = %s and agent_id = %s", (customer, agent_id)
    ).fetchone()
    assert began
    mine = bill if bill and bill.customer == customer else None
    counted, at = (
        ("('SENDING','PAID')", "sent_at")
        if paying
        else ("('WAITING','READY','SENDING','PAID')", "coalesce(sent_at, requested_at)")
    )
    # Older rows cannot matter. The payer looks only at its own times, because the gate writes requested_at.
    recent = "sent_at > %(oldest)s" if paying else "requested_at > %(oldest)s"
    total = c.execute(
        f"""select coalesce(sum(amount_paise) filter (where {at} >= %(first)s), 0)::bigint as day,
                   coalesce(sum(amount_paise) filter (where {at} > %(month)s), 0)::bigint as month,
                   count(*) filter (where state = 'WAITING') as waiting
            from payments where customer_id = %(customer)s and agent_id = %(agent)s and state in {counted}
              and id <> %(self)s and {recent}""",  # noqa: S608 - fixed text, no outside values
        {
            "first": began["at"],
            "month": now - timedelta(days=30),
            "customer": customer,
            "agent": agent_id,
            "self": paying or 0,
            "oldest": now - timedelta(days=32),
        },
    ).fetchone()
    assert total
    payee, on_pass, busy, declined = "", False, None, None
    if mine:
        row = c.execute(
            "select name, exists (select 1 from pass_payees where pass_id = %s and biller_id = b.id) as ok from billers b where id = %s",
            (the_pass["id"], mine.biller),
        ).fetchone()
        payee, on_pass = (row["name"], row["ok"]) if row else ("This payee", False)
        busy = c.execute(
            "select 1 from payments where bill_id = %s and id <> %s and state in ('WAITING','READY','SENDING','PAID') limit 1",
            (mine.id, paying or 0),
        ).fetchone()
        declined = c.execute(
            "select 1 from payments where bill_id = %s and state = 'CLOSED' and rule = 'P09' and ended_at > %s limit 1",
            (mine.id, now - timedelta(hours=limits.declined_hours)),
        ).fetchone()
    return Facts(
        **base,
        pass_state=the_pass["state"],
        pass_ends=the_pass["ends_at"],
        per_payment=the_pass["per_payment_paise"],
        month=the_pass["month_paise"],
        approval_above=the_pass["approval_above_paise"],
        bill_found=mine is not None,
        payee=payee,
        payee_on_pass=on_pass,
        bill_paid=bool(mine and (mine.paid or busy)),
        declined=bool(declined),
        bill_amount=mine.amount_paise if mine else 0,
        last_amount=mine.last_paise if mine else 0,
        first_day=now - began["at"] < timedelta(hours=24),
        day_total=total["day"],
        month_total=total["month"],
        waiting=total["waiting"],
    )
