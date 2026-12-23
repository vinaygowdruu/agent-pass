"""The pretend bank and billers, before any rule exists."""

from agent_pass.signing import seal


def permit(world, **change):
    p = {"id": "x" * 32, "payment": "AP-1", "bill": "MW-2231", "account": "50100022223333", "ifsc": "DEMO0000001",
         "amount_paise": 61000, "expires": int(world.clock.seconds()) + 60}  # fmt: skip
    return seal(world.permit_key, "permit", {**p, **change})


def send(world, text):
    return world.outside.post("/bank/payments", json={"permit": text}).status_code


def test_permit_works_once(world):
    good = permit(world)
    assert send(world, good) == 200
    assert send(world, good) == 409
    assert world.paid() == 61000
    assert world.out.bills["MW-2231"]["paid"]


def test_late_permit_is_refused(world):
    good = permit(world)
    world.clock.forward(seconds=61)
    assert send(world, good) == 403


def test_altered_or_wrong_kind_of_permit_is_refused(world):
    good = permit(world)
    assert send(world, good[:20] + ("A" if good[20] != "A" else "B") + good[21:]) == 403
    assert send(world, seal(world.other.key, "permit", {"id": "1"})) == 403
    assert send(world, seal(world.permit_key, "receipt", {"id": "1"})) == 403
    assert send(world, "rubbish") == 403
    assert world.paid() == 0


def test_same_payment_number_pays_once(world):
    assert send(world, permit(world)) == 200
    assert send(world, permit(world, id="y" * 32)) == 200
    assert send(world, permit(world, id="z" * 32, amount_paise=99)) == 409
    assert len(world.out.made) == 1


def test_records_need_their_keys(world):
    assert world.outside.get("/bank/payments").status_code == 401
    assert world.outside.get("/bills/MW-2231").status_code == 401
    assert world.outside.get("/billers", headers={"Authorization": "Bearer read"}).status_code == 401


def test_outside_remembers_after_a_restart(world, tmp_path):
    from sim.outside import Outside

    world.out.file = tmp_path / "o.json"
    good = permit(world)
    assert send(world, good) == 200
    again = Outside(world.permit_public, world.clock.seconds)
    again.file = world.out.file
    again.load()
    assert len(again.made) == 1 and "x" * 32 in again.used and again.bills["MW-2231"]["paid"]
