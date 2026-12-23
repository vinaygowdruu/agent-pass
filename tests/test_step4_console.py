"""What the customer and the analyst can do."""

import pytest

from agent_pass.db import Refused

ASK = {"bill_id": "CP-1042", "amount_paise": 284000}


def test_a_pass_needs_every_part(world, web):
    web.post("/login", json={"user": "Meera", "password": "a-password"})
    good = {
        "agent_id": "bill-helper",
        "payees": ["metro-water"],
        "per_payment_paise": 100000,
        "month_paise": 500000,
        "approval_above_paise": 100000,
        "days": 30,
    }
    for part in good:
        assert web.post("/passes", json={k: v for k, v in good.items() if k != part}).status_code == 422
    assert web.post("/passes", json={**good, "payees": []}).status_code == 422
    assert web.post("/passes", json=good).status_code == 201


@pytest.mark.parametrize(
    "change", [{"per": 500001}, {"month": 1500001}, {"ask": 200001}, {"days": 91}, {"days": 0}, {"payees": ["stranger"]}, {"agent": "nobody"}, {"per": 200000, "month": 100000}]
)  # fmt: skip
def test_limits_cannot_go_above_the_banks(world, change):
    with pytest.raises(Refused):
        world.new_pass(**change)


def test_a_new_pass_replaces_the_old_one(world):
    old = world.new_pass()
    r = world.agent.pay(old, "CP-1042", 284000)
    new = world.new_pass(payees=["metro-water"])
    assert world.state(r) == "CLOSED"
    assert "was revoked" in world.agent.pay(old, "MW-2231", 61000)["reason"]
    assert world.agent.pay(new, "MW-2231", 61000)["state"] == "READY"


def test_a_pass_ends(world):
    p = world.new_pass(days=1)
    world.clock.forward(hours=25)
    assert "has ended" in world.agent.pay(p, "MW-2231", 61000)["reason"]


def test_approve_and_decline(world):
    p = world.new_pass()
    big, odd = world.agent.pay(p, "CP-1042", 284000), world.agent.pay(p, "BG-0317", 145000)
    world.approve(big)
    world.approve(odd, yes=False)
    world.turn()
    assert (world.state(big), world.state(odd)) == ("PAID", "CLOSED")
    assert world.paid() == 284000
    assert world.receipt(big)["approved_by"] == "meera"


def test_an_approval_covers_only_what_was_shown(world):
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    for bill, amount in (("CP-1042", 1), ("MW-2231", 284000)):
        with pytest.raises(Refused, match="not the one you were shown"):
            world.console.answer(world.meera, r["payment"], True, bill, amount)
    assert world.state(r) == "WAITING"


def test_an_approval_works_once_and_not_late(world):
    p = world.new_pass()
    r = world.agent.pay(p, "CP-1042", 284000)
    world.approve(r)
    with pytest.raises(Refused, match="no longer waiting"):
        world.approve(r)
    late = world.agent.pay(p, "BG-0317", 145000)
    world.clock.forward(hours=24, minutes=1)
    with pytest.raises(Refused, match="no longer waiting"):
        world.approve(late)


def test_an_unused_approval_ends_after_ten_minutes(world):
    r = world.agent.pay(world.new_pass(), "CP-1042", 284000)
    world.approve(r)
    world.clock.forward(minutes=11)
    world.turn()
    assert world.state(r) == "CLOSED" and "10 minutes" in world.payment(r)["reason"]
    assert not world.out.made


def test_only_the_owner_can_answer_or_change(world):
    p = world.new_pass()
    r = world.agent.pay(p, "CP-1042", 284000)
    for act in (
        lambda: world.approve(r, user=world.arjun),
        lambda: world.approve(r, user=world.imran),
        lambda: world.console.revoke(world.arjun, p),
        lambda: world.console.revoke(world.imran, p),
        lambda: world.console.suspend(world.meera, "bill-helper"),
        lambda: world.console.stop(world.meera),
    ):
        with pytest.raises(Refused):
            act()
    assert world.state(r) == "WAITING"


def test_revoke_closes_everything_that_has_not_left(world):
    p = world.new_pass()
    ready, waiting = world.agent.pay(p, "MW-2231", 61000), world.agent.pay(p, "CP-1042", 284000)
    assert world.console.revoke(world.meera, p) == 0
    world.turn(3)
    assert (world.state(ready), world.state(waiting)) == ("CLOSED", "CLOSED")
    assert not world.out.made
    with pytest.raises(Refused, match="already revoked"):
        world.console.revoke(world.meera, p)
    with pytest.raises(Refused):
        world.console.resume(world.meera, p)


def test_pause_and_resume(world):
    p = world.new_pass()
    world.console.pause(world.meera, p)
    assert "is paused" in world.agent.pay(p, "MW-2231", 61000)["reason"]
    world.console.resume(world.meera, p)
    assert world.agent.pay(p, "MW-2231", 61000)["state"] == "READY"


def test_a_paused_pass_cannot_be_approved_on(world):
    p = world.new_pass()
    r = world.agent.pay(p, "CP-1042", 284000)
    for _ in range(5):
        world.agent.pay(p, "QC-7001", 490000)
    with pytest.raises(Refused, match="Resume it first"):
        world.approve(r)


def test_suspending_an_agent_works_for_every_customer(world):
    a, b = world.new_pass(), world.new_pass(user=world.arjun)
    r = world.agent.pay(a, "MW-2231", 61000)
    world.console.suspend(world.imran, "bill-helper")
    assert world.state(r) == "CLOSED"
    assert "suspended" in world.agent.pay(b, "CP-1077", 132000)["reason"]
    assert world.agent.call("GET", f"/v1/passes/{a}/bills").status_code == 403
    with pytest.raises(Refused):
        world.new_pass()
    world.console.restore(world.imran, "bill-helper")
    assert world.agent.pay(b, "CP-1077", 132000)["state"] == "READY"


def test_stop_and_restart(world):
    p = world.new_pass()
    r = world.agent.pay(p, "MW-2231", 61000)
    world.console.stop(world.imran)
    world.turn()
    assert not world.out.made and "stopped" in world.agent.pay(p, "FN-5120", 99900)["reason"]
    world.console.restart(world.imran)
    world.turn()
    assert world.state(r) == "PAID"


# ------------------------------------------------------------ over the web
def test_login_is_needed_and_guessing_is_slowed(world, web):
    assert web.get("/view").status_code == 401
    assert web.get("/view", headers={"X-Console": ""}).status_code == 403
    assert (
        web.post("/login", json={"user": "meera", "password": "a-password"}, headers={"X-Console": ""}).status_code
        == 403
    )
    assert web.post("/login", json={"user": "nobody", "password": "x"}).status_code == 401
    assert [web.post("/login", json={"user": "meera", "password": "x"}).status_code for _ in range(6)] == [401] * 5 + [
        429
    ]
    world.clock.forward(minutes=16)
    assert web.post("/login", json={"user": "meera", "password": "a-password"}).status_code == 200
    assert web.get("/view").json()["user"]["name"] == "Meera"
    web.post("/logout")
    assert web.get("/view").status_code == 401


def test_the_whole_story_over_the_web(world, web):
    web.post("/login", json={"user": "meera", "password": "a-password"})
    p = web.post(
        "/passes",
        json={
            "agent_id": "bill-helper",
            "payees": ["city-power", "metro-water"],
            "per_payment_paise": 500000,
            "month_paise": 1500000,
            "approval_above_paise": 200000,
            "days": 90,
        },
    ).json()["pass_id"]
    r = world.agent.pay(p, "CP-1042", 284000)
    v = web.get("/view").json()
    assert [(w["payee"], w["amount_paise"]) for w in v["waiting"]] == [("City Power", 284000)]
    assert web.post(f"/payments/{r['payment']}/approve", json={**ASK, "amount_paise": 5}).status_code == 409
    assert web.post(f"/payments/{r['payment']}/approve", json=ASK).status_code == 200
    d = world.agent.pay(p, "BG-0317", 145000)
    assert d["state"] == "REFUSED"
    world.turn()
    v = web.get("/view").json()
    assert v["passes"][0]["used"] == 284000 and v["passes"][0]["payees"] == ["City Power", "Metro Water"]
    paid = next(h for h in v["history"] if h["state"] == "PAID")
    checked = web.post("/receipts/check", json={"receipt": paid["receipt"]}).json()
    assert checked["genuine"] and checked["content"]["payee"] == "City Power"
    assert not web.post("/receipts/check", json={"receipt": paid["receipt"][:-9]}).json()["genuine"]
    assert web.post(f"/passes/{p}/pause").json() == {"already_left": 0}
    assert web.post(f"/passes/{p}/resume").status_code == 200
    assert web.post(f"/passes/{p}/revoke").status_code == 200
    assert web.post("/stop").status_code == 403
    assert web.get("/").status_code == 200 and web.get("/health").status_code == 200


def test_the_analysts_screen(world, web):
    p = world.new_pass()
    r = world.agent.pay(p, "CP-1042", 284000)
    world.agent.pay(p, "QC-7001", 490000)
    web.post("/login", json={"user": "imran", "password": "a-password"})
    v = web.get("/view").json()
    helper = next(a for a in v["agents"] if a["id"] == "bill-helper")
    assert (helper["refused"], helper["active"]) == (1, 1) and v["refusals"][0]["rule"] == "P03"
    assert web.post(f"/payments/{r['payment']}/approve", json=ASK).status_code == 403
    assert web.post("/payments/1/decline", json=ASK).status_code == 403
    for path in ("/agents/bill-helper/suspend", "/agents/bill-helper/restore", "/stop", "/restart"):
        assert web.post(path).status_code == 200
    assert web.post("/passes", json={"agent_id": 5}).status_code == 422


def test_the_screen_warns_when_a_part_is_down(world, web):
    web.post("/login", json={"user": "meera", "password": "a-password"})
    world.turn()
    world.watcher.beat("log", True)
    assert web.get("/view").json()["warning"] == ""
    world.out.list_down = True
    world.watcher.round()
    assert "cannot be checked" in web.get("/view").json()["warning"]
    world.clock.forward(minutes=3)
    assert "is not running" in web.get("/view").json()["warning"]
