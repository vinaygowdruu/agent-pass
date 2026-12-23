"""Moving money: the second check, permits, lost replies and receipts."""

import threading

import pytest

from agent_pass.verify import main as verify


def test_a_normal_payment_reaches_the_biller(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    assert world.state(r) == "PAID"
    assert [(x["account"], x["amount_paise"]) for x in world.out.made] == [("50100022223333", 61000)]


# ------------------------------------------------------------ a gate that has been taken over
def test_a_broken_gate_cannot_pay_without_a_signature(world):
    p = world.new_pass()
    r = world.agent.pay(p, "MW-2231", 61000)
    world.admin("update payments set bill_id = 'FN-5120', biller_id = 'fastnet', amount_paise = 99900")
    world.turn()
    assert world.state(r) == "CLOSED" and not world.out.made
    assert any("does not match what the agent signed" in a for a in world.alerts())


@pytest.mark.parametrize(
    "bill,amount,rule", [("QC-7001", 490000, "P03"), ("CP-1042", 284000, "P07"), ("MW-2231", 5, "P04")]
)
def test_a_broken_gate_that_says_yes_is_overruled(world, monkeypatch, bill, amount, rule):
    from agent_pass import gate
    from agent_pass.rules import Decision

    monkeypatch.setattr(gate, "decide", lambda *_: Decision("READY"))
    r = world.agent.pay(world.new_pass(), bill, amount)
    assert r["state"] == "READY"
    world.turn()
    assert world.state(r) == "CLOSED" and world.payment(r)["rule"] == rule and not world.out.made


def test_a_broken_gate_cannot_pass_the_limits(world, monkeypatch):
    from agent_pass import gate
    from agent_pass.rules import Decision

    monkeypatch.setattr(gate, "decide", lambda *_: Decision("READY"))
    p = world.new_pass()
    for _ in range(10):
        world.pay_new(p, 150000)
    world.admin("update payments set requested_at = '2020-01-01'")  # and it hides the times
    world.turn(12)
    assert world.paid() == 450000


def test_an_approval_for_another_bill_does_not_count(world):
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    world.approve(r)
    world.admin("update approvals set bill_id = 'MW-2231'")
    world.turn()
    assert world.state(r) == "CLOSED" and not world.out.made


def test_the_bill_is_read_again_before_paying(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.out.bills["MW-2231"]["amount_paise"] = 70000
    world.turn()
    assert world.state(r) == "CLOSED" and not world.out.made


def test_one_unusable_bill_does_not_hold_up_the_rest(world):
    p = world.new_pass()
    bad, good = world.agent.pay(p, "MW-2231", 61000), world.agent.pay(p, "FN-5120", 99900)
    world.out.bills["MW-2231"]["amount_paise"] = "rubbish"
    world.turn(2)
    assert (world.state(bad), world.state(good)) == ("CLOSED", "PAID")


# ------------------------------------------------------------ failures
def test_nothing_is_paid_while_the_bank_cannot_be_watched(world):
    p = world.new_pass()
    r = world.agent.pay(p, "MW-2231", 61000)
    world.out.list_down = True
    world.turn(3)
    assert world.state(r) == "READY" and not world.out.made
    world.out.list_down = False
    world.turn()
    assert world.state(r) == "PAID"


def test_nothing_is_paid_if_the_watcher_has_stopped(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.clock.forward(seconds=31)
    world.payer.round()
    assert world.state(r) == "READY" and not world.out.made


def test_nothing_is_paid_without_the_billers(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.out.billers_down = True
    world.payer.round()
    assert world.state(r) == "READY" and not world.out.made
    assert not world.one("select good from heartbeats where name = 'payer'")["good"]


def test_a_lost_reply_is_not_paid_twice(world):
    world.out.lose_replies = 1
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.payer.round()
    assert world.state(r) == "SENDING"
    world.clock.forward(minutes=5)
    world.turn(3)
    assert world.state(r) == "PAID" and len(world.out.made) == 1


def test_a_lost_request_is_tried_again_with_a_new_permit(world):
    world.out.drop_requests = 1
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    world.clock.forward(seconds=60)
    world.turn()
    assert world.state(r) == "SENDING"  # the first permit might still work, so wait
    world.clock.forward(seconds=10)
    world.turn(2)
    assert world.state(r) == "PAID" and len(world.out.made) == 1
    assert len(world.rows("select * from permits")) == 2


def test_an_approved_payment_can_be_tried_again(world):
    world.out.drop_requests = 1
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    world.approve(r)
    world.payer.round()
    world.clock.forward(minutes=20)
    world.turn(2)
    assert world.state(r) == "PAID"


def test_it_gives_up_after_three_tries(world):
    world.out.bank_down = True
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    for _ in range(5):
        world.turn()
        world.clock.forward(seconds=70)
        world.watcher.round()
    assert world.state(r) == "FAILED" and "No money moved" in world.payment(r)["reason"]
    world.out.bank_down = False
    assert (
        world.agent.pay(world.agent.pass_id(), "MW-2231", 61000)["state"] == "READY"
    )  # the bill can be asked for again


def test_a_closed_account_fails_once(world):
    world.out.closed.add("50100022223333")
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    world.clock.forward(seconds=70)
    world.turn()
    assert world.state(r) == "FAILED" and world.payment(r)["tries"] == 1


def test_revoked_between_two_tries(world):
    world.out.drop_requests = 1
    p = world.new_pass()
    r = world.agent.pay(p, "MW-2231", 61000)
    world.turn()
    assert world.console.revoke(world.meera, p) == 1  # "one payment is already on its way"
    world.clock.forward(seconds=70)
    world.turn(2)
    assert world.state(r) == "CLOSED" and not world.out.made


def test_no_answer_from_the_customer(world):
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    world.clock.forward(hours=25)
    world.turn()
    assert world.state(r) == "CLOSED" and "24 hours" in world.payment(r)["reason"]


def test_revoke_beats_the_payer(world):
    """Revoke and pay at the same moment, many times. No permit may be newer than a finished revoke."""
    for _ in range(12):
        p = world.new_pass()
        world.pay_new(p, 1000)
        done = {}

        def revoke(pass_id=p, done=done):
            done["left"] = world.console.revoke(world.meera, pass_id)
            done["permits"] = world.one("select count(*) as n from permits")["n"]

        t = threading.Thread(target=revoke)
        t.start()
        world.payer.round()
        t.join()
        assert world.one("select count(*) as n from permits")["n"] == done["permits"]
        world.turn()


# ------------------------------------------------------------ receipts
def test_every_answer_gets_a_receipt(world, tmp_path, capsys):
    p = world.new_pass()
    paid, no, closed = (
        world.agent.pay(p, "MW-2231", 61000),
        world.agent.pay(p, "QC-7001", 490000),
        world.agent.pay(p, "CP-1042", 284000),
    )
    world.approve(closed, yes=False)
    world.turn()
    assert [world.receipt(r)["result"] for r in (paid, no, closed)] == ["PAID", "REFUSED", "CLOSED"]
    assert world.receipt(no)["rule"] == "P03"
    text = world.one("select sealed from receipts where payment_id = %s", paid["payment"])["sealed"]
    file = tmp_path / "receipt.txt"
    file.write_text(text)
    assert verify(world.receipt_public, str(file)) == 0 and "Metro Water" in capsys.readouterr().out
    file.write_text(text.replace(text[30], "A" if text[30] != "A" else "B", 1))
    assert verify(world.receipt_public, str(file)) == 1
