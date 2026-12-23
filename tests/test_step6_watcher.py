"""Seeing what the bank really did."""

from agent_pass.signing import seal


def test_a_stolen_permit_key_is_noticed_and_everything_stops(world):
    p = world.new_pass()
    assert "PAID the thief" in world.attacks(p).stolen_permit_key(world.permit_key)[0]
    waiting = world.agent.pay(p, "MW-2231", 61000)
    world.turn()
    assert not world.running() and world.state(waiting) == "READY"
    assert any("₹4,900 to an account ending 8888" in a for a in world.alerts())


def test_a_real_payment_sent_elsewhere_is_noticed(world):
    """The payer is taken over: it uses a genuine request, but with the thief's account."""
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    real = world.bank.pay
    from agent_pass.signing import unseal

    def twisted(text):
        content = unseal(world.permit_public, "permit", text)
        return real(seal(world.permit_key, "permit", {**content, "account": "50100099998888"}))

    world.bank.pay = twisted
    world.turn()
    assert not world.running() and world.state(r) == "SENDING"


def test_a_forged_permit_pays_nothing(world):
    assert "refused" in world.attacks("x").forged_permit()[0] and not world.out.made


def test_a_list_that_restarts_is_noticed(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    world.out.made.clear()
    world.watcher.round()
    assert not world.running() and "no longer shows" in world.one("select reason from system_state")["reason"]


def test_rubbish_in_the_banks_list_stops_everything(world):
    world.out.made.append({"seq": "one"})
    world.watcher.round()
    assert not world.running()


def test_strange_values_are_stored_safely(world):
    world.out.made.append(
        {"seq": 1, "ref": "AP-²\x00", "account": "\x00" * 99, "ifsc": 5, "bill": None, "amount_paise": 10**40}
    )
    world.watcher.round()
    assert not world.running() and world.one("select * from bank_payments")["amount_paise"] == 0


def test_the_same_payment_listed_twice_is_noticed(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    world.out.made.append({**world.out.made[0], "seq": 2})
    world.watcher.round()
    assert not world.running()


def test_the_billers_must_answer_before_a_payment_is_matched(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.payer.round()
    world.out.billers_down = True
    world.watcher.round()
    assert world.running() and world.state(r) == "SENDING"
    world.out.billers_down = False
    world.turn()
    assert world.state(r) == "PAID"


def test_every_scripted_attack_pays_the_thief_nothing(world):
    from sim.attacks import NAMES

    for name in NAMES[:-1]:
        p = world.new_pass()
        assert getattr(world.attacks(p), name)()
        world.turn(6)
    assert world.running()
    assert not [x for x in world.out.made if x["account"] == "50100099998888"]
    assert world.paid() <= 500000
