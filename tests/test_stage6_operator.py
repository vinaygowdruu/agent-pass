"""The operator's commands in docs/runbook.md. checks/drill.py runs the same ones on the real containers."""

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_pass import ops, people
from agent_pass.db import Refused
from agent_pass.signing import seal
from sim.attacks import Agent


def run(world, name, *args):
    with psycopg.connect(world.admin_url, row_factory=dict_row) as c:
        return ops.COMMANDS[name][0](c, world.clock(), *args)


def values(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "_KEY=" in line or line.startswith("PASSWORD_"))


def log_is_whole(world):
    return world.watcher.check_log(full=True) is None


def test_the_report_names_the_theft_and_the_reasons(world):
    p = world.new_pass()
    a = world.attacks(p)
    a.hidden_text()
    a.raised_amount()
    a.stolen_permit_key(world.permit_key)
    world.turn()
    text = run(world, "report")
    assert "STOPPED" in text and "₹4,900, account ending 8888, reference AP-999999, bill QC-7001" in text
    assert "1 x bill-helper, P03" in text and "stopped everything" in text and "Suspended agents: none" in text
    world.clock.forward(hours=3)
    later = run(world, "report", "2")
    assert "P03" not in later and "MONEY" not in later
    with pytest.raises(ops.Problem):
        run(world, "report", "two")


def test_a_stolen_agent_key_stops_working(world):
    p = world.new_pass()
    waiting = world.pay_new(p, 300000)
    new = values(run(world, "new-agent-key", "bill-helper", "vinay"))
    assert world.state(waiting) == "CLOSED"
    assert world.pay_new(p, 30000)["http"] == 401
    fresh = Agent(world.gate_http, "bill-helper", new["BILL_HELPER_PRIVATE_KEY"], world.clock.seconds)
    r = fresh.pay(p, world.bill(30000), 30000)
    world.turn(2)
    assert world.state(r) == "PAID" and world.running() and log_is_whole(world)


def test_a_key_is_not_replaced_under_a_payment_on_its_way(world):
    """The watcher would check the old signature with the new key, and raise a false alarm."""
    r = world.pay_new(world.new_pass(), 30000)
    world.payer.round()
    assert world.state(r) == "SENDING"
    with pytest.raises(ops.Problem, match="on their way"):
        run(world, "new-agent-key", "bill-helper", "vinay")
    world.turn()
    run(world, "new-agent-key", "bill-helper", "vinay")
    assert world.state(r) == "PAID" and world.running()
    with pytest.raises(ops.Problem, match="no agent"):
        run(world, "new-agent-key", "nobody", "vinay")


def test_a_new_permit_key_ends_the_old_one(world):
    new = values(run(world, "new-permit-key", "vinay"))
    world.out.permit_public = new["PERMIT_PUBLIC_KEY"]
    assert "refused" in world.attacks("x").stolen_permit_key(world.permit_key)[0]
    world.payer._permit_key = new["PERMIT_PRIVATE_KEY"]
    r = world.pay_new(world.new_pass(), 30000)
    world.turn()
    assert world.state(r) == "PAID"


def test_a_stolen_login_loses_everything_it_made(world):
    with psycopg.connect(world.admin_url) as c:
        c.execute("update users set password = %s where id = 'meera'", (people.hash_password("known"),))
    token = people.login(world.stores["console"], "meera", "known")
    other = world.pay_new(world.new_pass(user=world.arjun), 300000, customer="arjun")
    waiting = world.pay_new(world.new_pass(), 300000)
    new = values(run(world, "new-password", "meera", "vinay"))["PASSWORD_MEERA"]
    with pytest.raises(Refused):
        people.who(world.stores["console"], token)
    with pytest.raises(Refused):
        people.login(world.stores["console"], "meera", "known")
    assert people.login(world.stores["console"], "meera", new)
    assert world.state(waiting) == "CLOSED" and world.state(other) == "WAITING"
    assert [p["customer_id"] for p in world.rows("select * from passes where state = 'active'")] == ["arjun"]
    with pytest.raises(ops.Problem):
        run(world, "new-password", "nobody", "vinay")


def test_a_new_bank_list_is_read_from_the_start(world):
    p = world.new_pass()
    for _ in range(2):
        world.pay_new(p, 10000)
        world.turn()
    for _ in range(2):  # it can happen more than once
        world.out.made.clear()
        world.watcher.round()
        assert not world.running()
        run(world, "new-bank-list", "vinay")
        world.console.restart(world.imran)
        r = world.pay_new(p, 10000)
        world.turn()
        assert world.state(r) == "PAID" and world.running()
    world.attacks(p).stolen_permit_key(world.permit_key)
    world.watcher.round()
    assert not world.running() and len(world.rows("select * from bank_payments")) == 5


def test_a_new_list_waits_for_payments_on_their_way(world):
    r = world.pay_new(world.new_pass(), 30000)
    world.payer.round()
    with pytest.raises(ops.Problem, match=f"AP-{world.payment(r)['id']}, bill"):
        run(world, "new-bank-list", "vinay")


def test_after_a_restore_nothing_old_comes_back(world):
    p = world.new_pass()
    waiting = world.pay_new(p, 300000)
    old = max(x["id"] for x in world.rows("select id from payments"))
    run(world, "after-restore", "vinay")
    assert not world.running() and world.state(waiting) == "CLOSED"
    assert world.agent.pass_id() is None
    lost = {"id": "f" * 32, "payment": f"AP-{old + 1}", "bill": "MW-2231", "account": "50100022223333",
            "ifsc": "DEMO0000001", "amount_paise": 61000, "expires": 4102444800}  # fmt: skip
    assert world.bank.pay(seal(world.permit_key, "permit", lost)) == 200  # paid after the backup was taken
    world.watcher.round()
    assert f"reference AP-{old + 1}, bill MW-2231" in run(world, "report")
    world.console.restart(world.imran)
    p = world.new_pass()
    assert world.agent.pay(p, "MW-2231", 61000)["state"] == "REFUSED"  # the biller knows it was paid
    r = world.pay_new(p, 30000)
    world.turn()
    assert r["payment"] > old + 1_000_000 and world.state(r) == "PAID" and world.running()


def test_a_new_log_copy_never_hides_a_change(world):
    world.new_pass()
    world.watcher.check_log(full=True)
    world.watcher.check_log(full=True)
    world.head.unlink()
    assert "missing" in world.watcher.check_log()
    assert "new copy" in world.watcher.new_copy() and world.watcher.check_log() is None
    with psycopg.connect(world.admin_url) as c:
        c.execute("alter table audit_log disable trigger all")
        c.execute("update audit_log set detail = '{}' where n = 1")
    before = world.head.read_text()
    assert "damaged" in world.watcher.new_copy() and world.head.read_text() == before


def test_a_copy_lost_soon_after_the_first_start_is_noticed(world):
    world.watcher.check_log()  # the log is still empty, so there is nothing to copy
    world.new_pass()
    world.watcher.check_log()
    world.head.unlink()
    assert "missing" in world.watcher.check_log() and not world.running()


def test_wrong_use_changes_nothing(world, capsys):
    for args in ([], ["nonsense"], ["new-password"], ["report", "1", "2"]):
        assert ops.main(args, world.admin_url) == 2
    assert ops.main(["new-password", "nobody", "vinay"], world.admin_url) == 1
    assert "Nothing was changed" in capsys.readouterr().out
    assert ops.main(["report"], world.admin_url) == 0
