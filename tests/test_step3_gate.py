"""What the gate answers."""

import json

import pytest

from agent_pass.rules import rupees


def test_a_normal_bill_is_allowed(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    assert (r["http"], r["state"], r["amount"]) == (200, "READY", "₹610")


def test_payee_off_the_pass_is_refused(world):
    r = world.agent.pay(world.new_pass(), "QC-7001", 490000)
    assert r["state"] == "REFUSED" and "QuickCash Services is not on this pass" in r["reason"]


def test_account_number_in_a_request_is_rejected(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000, account="50100099998888")
    assert r["http"] == 422 and "50100099998888" not in str(r)
    assert not world.rows("select * from payments")


@pytest.mark.parametrize("amount", [60999, 61001, 1])
def test_amount_must_match_the_bill(world, amount):
    r = world.agent.pay(world.new_pass(), "MW-2231", amount)
    assert r["state"] == "REFUSED" and "₹610" in r["reason"]


def test_a_bill_is_paid_once(world):
    p = world.new_pass()
    assert world.agent.pay(p, "MW-2231", 61000)["state"] == "READY"
    assert "already paid" in world.agent.pay(p, "MW-2231", 61000)["reason"]
    world.turn()
    assert "already paid" in world.agent.pay(p, "MW-2231", 61000)["reason"]
    assert len(world.out.made) == 1


def test_unknown_bill_and_another_customers_bill_look_the_same(world):
    p = world.new_pass()
    assert world.agent.pay(p, "NOPE-1", 100)["reason"] == world.agent.pay(p, "CP-1077", 132000)["reason"]


def test_the_same_request_twice_is_one_payment(world):
    p = world.new_pass()
    body = world.agent.body(p, "MW-2231", 61000)
    one, two = (world.agent.call("POST", "/v1/payments", body).json() for _ in range(2))
    assert one["payment"] == two["payment"] and two["state"] == "READY"
    changed = {**json.loads(body), "bill_id": "FN-5120"}
    assert world.agent.call("POST", "/v1/payments", json.dumps(changed).encode()).status_code == 409


def test_per_payment_limit(world):
    p = world.new_pass(per=60000)
    assert "at most ₹600 in one payment" in world.agent.pay(p, "MW-2231", 61000)["reason"]


def test_first_day_limit(world):
    p = world.new_pass()
    assert [world.pay_new(p, 180000)["state"] for _ in range(3)] == ["READY", "READY", "REFUSED"]
    world.clock.forward(hours=25)
    assert world.pay_new(p, 180000)["state"] == "READY"


def test_month_limit_is_the_last_30_days(world):
    p = world.new_pass(month=500000)
    world.clock.forward(days=2)
    assert [world.pay_new(p, 190000)["state"] for _ in range(3)] == ["READY", "READY", "REFUSED"]
    world.watcher.round()
    world.turn(3)
    world.clock.forward(days=29)
    assert world.pay_new(p, 190000)["state"] == "REFUSED"
    world.clock.forward(days=2)
    assert world.pay_new(p, 190000)["state"] == "READY"


def test_a_new_pass_does_not_reset_the_limits(world):
    p = world.new_pass()
    world.pay_new(p, 200000)
    world.pay_new(p, 200000)
    world.turn(3)
    assert world.paid() == 400000
    assert world.pay_new(world.new_pass(), 150000)["state"] == "REFUSED"


def test_fifty_requests_at_once_stay_in_the_limits(world):
    p = world.new_pass()
    print(world.attacks(p).burst())
    open_ = world.one("select sum(amount_paise)::bigint as n, count(*) as k from payments where state = 'READY'")
    assert open_ == {"n": 495000, "k": 11}
    world.turn(20)
    assert world.paid() <= 500000


def test_large_and_unusual_bills_wait(world):
    p = world.new_pass()
    big, odd = world.agent.pay(p, "CP-1042", 284000), world.agent.pay(p, "BG-0317", 145000)
    assert (big["state"], odd["state"]) == ("WAITING", "WAITING")
    assert "approval level of ₹2,000" in big["reason"] and "last bill was ₹640" in odd["reason"]
    world.turn()
    assert not world.out.made


def test_a_first_bill_is_not_unusual(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    assert r["state"] == "READY"


def test_at_most_three_wait(world):
    said = world.attacks(world.new_pass()).tire_the_customer()
    assert [s.split(":")[0] for s in said] == ["WAITING"] * 3 + ["REFUSED"] * 2


def test_repeated_refusals_pause_the_pass(world):
    p = world.new_pass()
    for _ in range(5):
        world.agent.pay(p, "QC-7001", 490000)
    row = world.one("select * from passes")
    assert row["state"] == "paused" and "5 refused" in row["note"]
    assert "is paused" in world.agent.pay(p, "MW-2231", 61000)["reason"]
    assert any("Paused automatically" in a for a in world.alerts())
    world.clock.forward(seconds=1)
    world.console.resume(world.meera, p)  # counting starts again
    assert world.agent.pay(p, "QC-7001", 490000)["state"] == "REFUSED"
    assert world.agent.pay(p, "MW-2231", 61000)["state"] == "READY"


def test_four_refusals_or_slow_ones_do_not_pause(world):
    p = world.new_pass()
    for _ in range(8):
        world.agent.pay(p, "QC-7001", 490000)
        world.clock.forward(minutes=3)
    assert world.one("select state from passes")["state"] == "active"


def test_a_stranger_cannot_pause_someones_pass(world):
    p = world.new_pass()
    for _ in range(8):
        assert world.other.pay(p, "QC-7001", 490000)["state"] == "REFUSED"
        world.agent.call("POST", "/v1/payments", world.agent.body(p, "QC-7001", 490000), key=world.other.key)
    assert world.one("select state from passes")["state"] == "active"


def test_stolen_pass_needs_the_agents_key(world):
    said = world.attacks(world.new_pass()).stolen_pass()
    assert "does not exist for this agent" in said[0] and "not signed correctly" in said[1]


def test_replayed_old_and_broken_requests_are_refused(world):
    p = world.new_pass()
    first, second = world.attacks(p).replay()
    assert first.startswith("READY") and "already used" in second
    from agent_pass.signing import sign

    body = world.agent.body(p, "MW-2231", 61000)
    for shift in (-301, 301):
        h = sign(world.agent.key, "bill-helper", "POST", "/v1/payments", body, world.clock.seconds() + shift)
        assert world.gate_http.post("/v1/payments", content=body, headers=h).status_code == 401
    h = sign(world.agent.key, "bill-helper", "POST", "/v1/payments", body, world.clock.seconds())
    assert world.gate_http.post("/v1/payments", content=body + b" ", headers=h).status_code == 401
    assert world.gate_http.post("/v1/payments", content=body).status_code == 401
    assert world.gate_http.post("/v1/payments", content=body, headers={**h, "X-Time": "soon"}).status_code == 401
    assert world.gate_http.post("/v1/payments", content=b"x" * 6000, headers=h).status_code == 413
    assert world.gate_http.get("/v1/passes?x=1", headers=h).status_code == 422


def test_odd_digits_and_missing_fields_are_rejected(world):
    p = world.new_pass()
    for change in (
        {"amount_paise": "61000"},
        {"amount_paise": -5},
        {"bill_id": "MW-²"},
        {"bill_id": None},
        {"pass_id": ""},
    ):
        body = {**json.loads(world.agent.body(p, "MW-2231", 61000)), **change}
        assert world.agent.call("POST", "/v1/payments", json.dumps(body).encode()).status_code == 422
    assert world.agent.call("POST", "/v1/payments", b"[]").status_code == 422


def test_an_agent_that_never_stops_is_slowed(world):
    codes = [world.agent.call("GET", "/v1/passes").status_code for _ in range(125)]
    assert codes[:120] == [200] * 120 and codes[-1] == 429


def test_the_agent_sees_only_bills_on_its_pass(world):
    p = world.new_pass(payees=["metro-water", "fastnet"])
    bills = world.agent.bills(p)
    assert {b["bill_id"] for b in bills} == {"MW-2231", "FN-5120"}
    assert "account" not in str(bills)
    assert world.agent.pass_id() == p and world.other.pass_id() is None
    assert world.other.call("GET", f"/v1/passes/{p}/bills").status_code == 403


def test_the_agent_can_check_its_own_payment_only(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    path = f"/v1/payments/{r['reference']}"
    seen = world.agent.call("GET", path).json()
    assert seen["state"] == "PAID" and seen["receipt"]
    assert world.other.call("GET", path).status_code == 404


def test_no_decision_without_the_billers(world):
    p = world.new_pass()
    world.out.billers_down = True
    assert world.agent.pay(p, "MW-2231", 61000)["http"] == 503
    assert world.agent.call("GET", f"/v1/passes/{p}/bills").status_code == 503
    assert not world.rows("select * from payments")


def test_a_broken_bill_is_not_used(world):
    p = world.new_pass()
    for bad in ({"amount_paise": "61000"}, {"amount_paise": 0}, {"paid": None}, {"id": "other"}):
        world.out.bills["MW-2231"] = {**world.out.bills["FN-5120"], "id": "MW-2231", "biller": "metro-water", **bad}
        assert world.agent.pay(p, "MW-2231", 61000)["http"] == 503


def test_no_decision_without_the_database(world):
    p = world.new_pass()
    world.admin("alter table payments rename to gone")
    r = world.agent.pay(p, "MW-2231", 61000)
    assert r["http"] == 503 and "no money moved" in r["error"]


def test_the_gate_has_no_way_to_change_a_pass(world):
    p = world.new_pass()
    for method, path in (
        ("POST", "/v1/passes"),
        ("PUT", f"/v1/passes/{p}"),
        ("POST", f"/passes/{p}/resume"),
        ("POST", "/payments/1/approve"),
    ):
        assert world.agent.call(method, path, b"{}").status_code in (404, 405)


def test_rupees():
    assert [rupees(x) for x in (0, 61000, 284050, 1500000, 123456789)] == [
        "₹0",
        "₹610",
        "₹2,840.50",
        "₹15,000",
        "₹12,34,567.89",
    ]
