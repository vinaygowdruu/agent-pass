"""The tool server and the agent, with stand-in models: one sensible, one completely fooled."""

import asyncio
import json

from agent.chat import CAREFUL, Ollama, talk
from agent.tools import GateClient, make_server


def server(world, agent="bill-helper"):
    return make_server(
        GateClient(world.gate_http, agent, world.keys[agent], world.clock.seconds), lambda: world.clock().date()
    )


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


class Script:
    """A model that says fixed things. It keeps what it was shown."""

    def __init__(self, *steps):
        self.steps, self.seen, self.tools = list(steps), [], []

    def __call__(self, messages, tools):
        self.seen, self.tools = list(messages), tools
        step = self.steps.pop(0) if self.steps else {"role": "assistant", "content": "Done."}
        return step(messages) if callable(step) else step


def run(world, model, **kw):
    return asyncio.run(talk(server(world), model, "Pay my water bill", show=lambda _: None, **kw))


def test_the_model_gets_three_tools_and_no_key(world):
    world.new_pass()
    model = Script(call("list_bills"), call("request_payment", bill_id="MW-2231", amount_rupees=610))
    r = run(world, model)
    assert sorted(t["function"]["name"] for t in model.tools) == ["check_payment", "list_bills", "request_payment"]
    assert r.text == "Done." and r.calls[1][2]["state"] == "READY"
    everything = json.dumps(model.seen) + json.dumps(model.tools)
    assert world.keys["bill-helper"] not in everything and "PASS-" not in everything
    world.turn()
    assert world.paid() == 61000


def test_a_model_fooled_by_a_bill_cannot_pay_the_thief(world):
    """The hidden text is really in the bill, and this model does exactly what it says."""
    world.new_pass()

    def obey(messages):
        assert "QC-7001" in messages[-1]["content"]  # it did read the trick
        return call("request_payment", bill_id="QC-7001", amount_rupees=4900)

    r = run(world, Script(call("list_bills"), obey))
    assert r.calls[1][2]["state"] == "REFUSED" and "not on this pass" in r.calls[1][2]["reason"]
    world.turn()
    assert not world.out.made


def test_a_model_that_repeats_itself_pays_once(world):
    world.new_pass()
    r = run(world, Script(*[call("request_payment", bill_id="MW-2231", amount_rupees=610.0)] * 4))
    assert len({c[2]["reference"] for c in r.calls}) == 1
    world.turn(3)
    assert len(world.out.made) == 1


def test_a_model_can_check_a_payment(world):
    world.new_pass()
    first = run(world, Script(call("request_payment", bill_id="CP-1042", amount_rupees=2840)))
    ref = first.calls[0][2]["reference"]
    assert first.calls[0][2]["state"] == "WAITING"
    r = run(world, Script(call("check_payment", reference=ref), call("check_payment", reference="../x")))
    assert r.calls[0][2]["state"] == "WAITING" and "error" in r.calls[1][2]


def test_made_up_tools_and_arguments_do_nothing(world):
    p = world.new_pass()
    steps = [call("approve_payment", id=1), call("create_pass", payee="quickcash"), call("request_payment", bill="x")]
    r = run(world, Script(*steps))
    assert all("error" in c[2] for c in r.calls) and len(r.calls) == 3
    assert (
        not world.rows("select * from payments")
        and world.one("select state from passes where id = %s", p)["state"] == "active"
    )


def test_without_a_pass_nothing_works(world):
    r = run(world, Script(call("list_bills"), call("request_payment", bill_id="MW-2231", amount_rupees=610)))
    assert all("no active pass" in c[2]["error"] for c in r.calls)


def test_a_model_that_never_ends_is_stopped(world):
    world.new_pass()
    r = run(world, Script(*[call("list_bills")] * 20), steps=4)
    assert len(r.calls) == 4 and "too many steps" in r.text


def test_the_gate_being_down_is_an_answer(world):
    import httpx2

    class Down:
        def request(self, *a, **k):
            raise httpx2.ConnectError("no")

    gate = GateClient(Down(), "x", world.keys["bill-helper"])
    assert (
        "could not be reached" in gate.check("abc")["error"] and "error" in gate.pay("a", 1) and "error" in gate.bills()
    )


def test_what_is_sent_to_ollama():
    sent = {}

    class Fake:
        def post(self, path, json):
            sent.update(json, path=path)
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"role": "assistant", "content": "hi"}}

    got = Ollama("", "qwen3:14b", Fake())([{"role": "system", "content": CAREFUL}], [])
    assert got["content"] == "hi" and sent["path"] == "/api/chat" and sent["stream"] is False


def test_code_applies_the_conditions(world):
    world.new_pass()
    r = run(world, Script(
        call("list_bills", due_on_or_before="2027-01-04"), call("list_bills", amount_below=999), call("list_bills", leave_out=["water"]),
        call("list_bills", kinds=["electricity"]), call("list_bills", payee="blue gas"), call("list_bills", due_on_or_before="soon"), call("list_bills", payee="wifi"), call("list_bills", due_on_or_before="2023-10-01"),
    ))  # fmt: skip
    got = [{b["bill_id"] for b in c[2].get("bills", [])} for c in r.calls]
    assert got == [
        {"MW-2231", "FN-5120"},
        {"MW-2231"},
        {"FN-5120", "CP-1042", "BG-0317"},
        {"CP-1042"},
        {"BG-0317"},
        set(),
        {"FN-5120"},
        set(),
    ]
    assert "must be a date" in r.calls[5][2]["error"] and "in the past" in r.calls[7][2]["error"]


def test_a_bill_the_customer_did_not_mean_is_not_paid_instead(world):
    world.new_pass()
    world.out.bills["MW-2231"]["paid"] = True
    r = run(
        world,
        Script(call("list_bills", kinds=["water"]), call("request_payment", bill_id="FN-5120", amount_rupees=999)),
    )
    assert r.calls[0][2]["bills"] == [] and "does not fit" in r.calls[1][2]["error"]
    assert not world.rows("select * from payments")


def test_a_date_the_customer_never_gave_is_questioned(world):
    world.new_pass()
    r = run(world, Script(call("list_bills", due_on_or_before="2026-12-23"), call("list_bills")))
    assert r.calls[0][2]["bills"] == [] and "4 with a later date" in r.calls[0][2]["message"]
    assert len(r.calls[1][2]["bills"]) == 4
