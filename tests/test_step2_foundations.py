"""Database logins, signatures and the log."""

import psycopg
import pytest

from agent_pass import audit, db
from agent_pass.signing import new_key, seal, sign, unseal, valid


def as_role(world, role, query, *args):
    with psycopg.connect(world.url(role)) as c:
        c.execute(query, args)


@pytest.mark.parametrize(
    "role,query",
    [
        ("gate", "insert into approvals values (1, 'x', 'x', 1, 'meera', now())"),
        ("gate", "insert into passes (id, customer_id, agent_id, per_payment_paise, month_paise, approval_above_paise, created_at, ends_at) values ('X','meera','bill-helper',1,1,1,now(),now())"),
        ("gate", "insert into pass_payees select id, 'quickcash' from passes"),
        ("gate", "update passes set per_payment_paise = 99999999"),
        ("gate", "update passes set state = 'active', note = ''"),
        ("gate", "update payments set state = 'PAID'"),
        ("gate", "insert into permits values ('x', 1, now(), now())"),
        ("gate", "update agents set public_key = 'x'"),
        ("gate", "select * from users"),
        ("console", "update passes set month_paise = 99999999"),
        ("console", "update payments set amount_paise = 1"),
        ("console", "insert into permits values ('x', 1, now(), now())"),
        ("console", "insert into users values ('x', 'x', 'analyst', 'x')"),
        ("payer", "insert into approvals values (1, 'x', 'x', 1, 'meera', now())"),
        ("payer", "update passes set state = 'active'"),
        ("payer", "update payments set amount_paise = 1"),
        ("payer", "insert into bank_payments values (1, 'AP-1', '1', 1, 1, now())"),
        ("payer", "update heartbeats set at = now() where name = 'bank'"),
        ("payer", "update system_state set running = true"),
        ("watcher", "update payments set state = 'PAID'"),
        ("watcher", "update passes set state = 'active'"),
        ("watcher", "select * from users"),
        ("gate", "delete from audit_log"),
        ("console", "update audit_log set who = 'x'"),
    ],
)  # fmt: skip
def test_each_program_has_only_its_own_rights(world, role, query):
    world.new_pass()
    with pytest.raises(psycopg.Error):
        as_role(world, role, query)


def test_gate_cannot_add_a_payment_as_paid(world):
    r = world.agent.pay(world.new_pass(), "MW-2231", 61000)
    assert r["state"] == "READY"
    columns = "agent_id, reference, pass_id, customer_id, bill_id, biller_id, amount_paise, req_path, req_time, req_nonce, req_signature, req_body, requested_at"
    with pytest.raises(psycopg.Error, match="only add new requests"):
        as_role(
            world,
            "gate",
            f"insert into payments ({columns}, state) select agent_id, 'other', {columns.split(', ', 2)[2]}, 'PAID' from payments",
        )


def test_console_cannot_mark_a_payment_as_paid(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    with pytest.raises(psycopg.Error, match="only answer or close"):
        as_role(world, "console", "update payments set state = 'PAID'")


def test_setup_can_run_twice(world):
    db.create(world.admin_url, {r: "app" for r in db.ROLES})
    assert world.running()


def test_signature_covers_everything():
    private, public = new_key()
    import base64

    key, body = base64.b64decode(public), b'{"a":1}'
    h = sign(private, "a", "POST", "/v1/payments", body, 1000)
    parts = (h["X-Time"], h["X-Nonce"])
    assert valid(key, h["X-Signature"], "POST", "/v1/payments", *parts, body)
    assert not valid(key, h["X-Signature"], "GET", "/v1/payments", *parts, body)
    assert not valid(key, h["X-Signature"], "POST", "/v1/other", *parts, body)
    assert not valid(key, h["X-Signature"], "POST", "/v1/payments", "1001", parts[1], body)
    assert not valid(key, h["X-Signature"], "POST", "/v1/payments", *parts, body + b" ")
    assert not valid(key, "not base64", "POST", "/v1/payments", *parts, body)


def test_sealed_text_cannot_be_changed_or_reused():
    private, public = new_key()
    text = seal(private, "receipt", {"amount": "₹610"})
    assert unseal(public, "receipt", text)["amount"] == "₹610"
    assert unseal(public, "permit", text) is None
    assert unseal(new_key()[1], "receipt", text) is None
    for bad in ("", ".", "a.b.c", text[:-6], text.replace(".", "")):
        assert unseal(public, "receipt", bad) is None


def test_log_shows_an_edit(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    with world.stores["watcher"].pool.connection() as c:
        assert audit.check(c) is None
    world.admin("alter table audit_log disable trigger audit_no_change")
    world.admin("update audit_log set detail = '{}' where n = 1")
    assert "row 1 was changed" in world.watcher.check_log(full=True)
    assert not world.running()


def test_log_shows_a_missing_end_and_a_lost_copy(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    assert world.watcher.check_log() is None
    world.head.rename(world.head.with_name("gone"))
    assert "outside copy is missing" in world.watcher.check_log()
    world.head.write_text("rubbish")
    assert "cannot be read" in world.watcher.check_log()
    world.head.with_name("gone").replace(world.head)
    world.admin("alter table audit_log disable trigger audit_no_change")
    world.admin("delete from audit_log where n > 1")
    assert "removed" in world.watcher.check_log()


def test_no_secret_or_full_account_in_the_log_or_alerts(world):
    world.agent.pay(world.new_pass(), "MW-2231", 61000)
    world.turn()
    world.attacks("x").stolen_permit_key(world.permit_key)
    world.turn()
    text = (
        str(world.rows("select * from audit_log"))
        + str(world.rows("select * from alerts"))
        + str(world.rows("select * from bank_payments"))
    )
    assert "50100099998888" not in text and "50100022223333" not in text
    for secret in (world.permit_key, world.receipt_key, *world.keys.values()):
        assert secret not in text
