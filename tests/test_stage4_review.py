"""Weaknesses looked for after the build. Each test failed, or was missing, before its fix."""

import threading

import psycopg
import pytest

from agent_pass.db import lock_customer
from agent_pass.signing import seal, unseal


def test_a_declined_bill_is_not_asked_again_at_once(world):
    p = world.new_pass()
    r = world.agent.pay(p, "CP-1042", 284000)
    world.approve(r, yes=False)
    again = world.agent.pay(p, "CP-1042", 284000)
    assert again["state"] == "REFUSED" and "declined" in again["reason"]
    world.clock.forward(hours=25)
    assert world.agent.pay(p, "CP-1042", 284000)["state"] == "WAITING"


def test_one_unreachable_bill_does_not_hold_up_the_rest(world):
    """The biller answers for every bill except the oldest one."""
    p = world.new_pass()
    bad, good = world.agent.pay(p, "MW-2231", 61000), world.agent.pay(p, "FN-5120", 99900)
    world.out.broken_bills = {"MW-2231"}
    world.turn(3)
    assert (world.state(bad), world.state(good)) == ("READY", "PAID")
    world.out.broken_bills = set()
    world.turn(2)
    assert world.state(bad) == "PAID"


def test_one_bad_bill_does_not_hide_the_others(world):
    p = world.new_pass()
    world.out.bills["BG-0317"]["amount_paise"] = "rubbish"
    assert {b["bill_id"] for b in world.agent.bills(p)} == {"MW-2231", "FN-5120", "CP-1042"}


@pytest.mark.parametrize(
    "old,new",
    [("REFUSED", "SENDING"), ("REFUSED", "READY"), ("WAITING", "READY"), ("WAITING", "SENDING"), ("CLOSED", "SENDING")],
)
def test_the_payer_cannot_bring_back_a_refused_payment(world, old, new):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.admin("update payments set state = %s where id = %s", old, r["payment"])
    with psycopg.connect(world.url("payer")) as c, pytest.raises(psycopg.Error, match="payer may not"):
        c.execute("update payments set state = %s where id = %s", (new, r["payment"]))


def steal(world, r, biller, bill_id, amount):
    """A payer that has been taken over pays a request the agent signed but nobody allowed."""
    world.admin("insert into permits values ('stolen', %s, now(), now())", r["payment"])
    world.admin("update payments set state = 'SENDING' where id = %s", r["payment"])
    b = world.out.billers[biller]
    content = {"id": "s" * 32, "payment": f"AP-{r['payment']}", "bill": bill_id, "account": b.account, "ifsc": b.ifsc, "amount_paise": amount, "expires": int(world.clock.seconds()) + 60}  # fmt: skip
    assert world.bank.pay(seal(world.permit_key, "permit", content)) == 200
    world.watcher.round()


def test_a_refused_payee_paid_by_a_broken_payer_is_noticed(world):
    r = world.agent.pay(world.new_pass(), "QC-7001", 490000)
    assert r["state"] == "REFUSED"
    steal(world, r, "quickcash", "QC-7001", 490000)
    assert not world.running()


def test_a_payment_without_its_approval_is_noticed(world):
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    steal(world, r, "city-power", "CP-1042", 284000)
    assert not world.running()


def test_a_gate_that_lies_about_the_payee_is_noticed_by_the_payer(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.admin("update payments set biller_id = 'quickcash'")
    world.turn()
    assert world.state(r) == "CLOSED" and world.running() and not world.out.made


def test_a_busy_gate_cannot_delay_the_emergency_stop(world):
    """The stop and the gate once took the same two locks in opposite order, so one of them was thrown out."""
    world.attacks("x").stolen_permit_key(world.permit_key)
    from agent_pass import audit

    ready, go = threading.Event(), threading.Event()

    def busy_gate():
        with world.stores["gate"].pool.connection() as c:
            lock_customer(c, "meera")
            ready.set()
            go.wait(5)
            audit.write(c, world.clock(), "gate", "busy")

    t = threading.Thread(target=busy_gate)
    t.start()
    ready.wait(5)
    threading.Timer(0.7, go.set).start()
    world.watcher.round()  # raises if the database had to break a deadlock
    t.join()
    assert not world.running()
    assert world.one("select count(*) as n from audit_log where action = 'busy'")["n"] == 1


def test_a_huge_request_to_the_console_is_refused(world, web):
    assert web.post("/login", content=b"x" * 50_000).status_code == 413


def test_a_permit_never_outlives_the_payer(world):
    """Permits carry the exact bill, account and amount, and end within the time limit."""
    seen = []
    real = world.bank.pay
    world.bank.pay = lambda text: (seen.append(unseal(world.permit_public, "permit", text)), real(text))[1]
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    assert seen[0]["account"] == "50100022223333" and seen[0]["expires"] - world.clock.seconds() <= 60
