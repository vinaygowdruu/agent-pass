"""A random thief with the agent's key, sometimes with the gate as well. It knows none of the rules.

THIEF_RUNS=200 THIEF_STEPS=150 pytest tests/test_stage4_thief.py     for a long run
"""

import os
import random
from datetime import timedelta

import pytest

from agent_pass import gate
from agent_pass.db import Refused
from agent_pass.rules import Decision

RUNS, STEPS = int(os.environ.get("THIEF_RUNS", 6)), int(os.environ.get("THIEF_STEPS", 60))
PAYEES = ["city-power", "metro-water", "fastnet", "blue-gas", "quickcash"]


class Story:
    def __init__(self, world, seed, monkeypatch):
        self.w, self.r, self.patch = world, random.Random(seed), monkeypatch
        self.passes, self.bills, self.captured, self.last, self.permits = {}, [], [], [], []
        self.counts = {}
        real = world.bank.pay
        world.bank.pay = lambda text: (self.permits.append(text), real(text))[1]

    # ------------------------------------------------------------ the honest side
    def new_pass(self):
        payees = self.r.sample(PAYEES[:4], self.r.randint(1, 4))
        per, month = self.r.choice([100000, 300000, 500000, 500000]), self.r.choice([500000, 900000, 1500000])
        ask = self.r.choice([0, 50000, 200000])
        p = self.w.new_pass(payees=payees, per=per, month=month, ask=ask, days=self.r.choice([1, 30, 90]))
        for old in self.passes.values():
            old["ended"] = old["ended"] or self.w.clock()
        self.passes[p] = {
            "payees": payees,
            "per": per,
            "month": month,
            "ask": ask,
            "from": self.w.clock(),
            "ended": None,
        }

    def new_bill(self):
        if self.w.out.billers_down:
            return
        amount = self.r.choice([5000, 20000, 40000, 40000, 70000, 99900, 99900, 180000, 250000, 480000, 700000])
        customer = "meera" if self.r.random() < 0.9 else "arjun"
        live = [p for p in self.passes.values() if not p["ended"]]
        biller = self.r.choice(live[0]["payees"] if live and self.r.random() < 0.7 else PAYEES)
        self.bills.append((self.w.bill(amount, self.r.choice([amount, amount // 3]), biller, customer), amount))

    def look(self):
        """Meera mostly looks after her pass, and answers what is waiting."""
        for p in self.w.console.view(self.w.meera)["passes"]:
            if p["state"] == "paused" and not p["ended"]:
                self.w.console.resume(self.w.meera, p["id"])
        for x in self.w.console.view(self.w.meera)["waiting"]:
            self.w.console.answer(self.w.meera, x["id"], self.r.random() < 0.8, x["bill_id"], x["amount_paise"])

    def customer(self):
        what, live = (
            self.r.choice(["approve", "approve", "decline", "pause", "resume", "revoke"]),
            [p for p in self.passes if not self.passes[p]["ended"]],
        )
        waiting = self.w.console.view(self.w.meera)["waiting"]
        if what in ("approve", "decline") and waiting:
            x = self.r.choice(waiting)
            self.w.console.answer(self.w.meera, x["id"], what == "approve", x["bill_id"], x["amount_paise"])
        elif what == "revoke" and live and self.r.random() < 0.3:
            self.w.console.revoke(self.w.meera, live[0])
            self.passes[live[0]]["ended"] = self.w.clock()
        elif what in ("pause", "resume") and live:
            getattr(self.w.console, what)(self.w.meera, live[0])

    # ------------------------------------------------------------ the thief
    def ask(self):
        if not self.passes or not self.bills:
            return
        live = [p for p in self.passes if not self.passes[p]["ended"]]
        chosen = self.r.choice(live if live and self.r.random() < 0.9 else list(self.passes))
        bill, amount = self.r.choice(self.bills[-6:] if self.r.random() < 0.7 else self.bills)
        amount = self.w.out.bills[bill]["amount_paise"] if self.r.random() < 0.7 else amount
        if self.r.random() < 0.1:
            amount = self.r.choice([1, amount * 2, amount + 1, 10**13])
        r = self.w.agent.pay(chosen, bill, amount)
        if "payment" in r:
            self.last.append(r)

    def replay(self):
        if self.permits:
            self.w.outside.post("/bank/payments", json={"permit": self.r.choice(self.permits)})

    def other_agent(self):
        if self.passes and self.bills:
            bill, amount = self.r.choice(self.bills)
            self.w.other.pay(self.r.choice(list(self.passes)), bill, amount)

    def take_or_lose_the_gate(self):
        lying = self.r.random() < 0.35
        self.patch.setattr(gate, "decide", (lambda *_: Decision("READY")) if lying else REAL)

    def edit_a_row(self):
        """What a taken-over gate could have written in the first place."""
        if self.last:
            field, value = self.r.choice(
                [
                    ("biller_id", "quickcash"),
                    ("bill_id", "QC-7001"),
                    ("amount_paise", 1),
                    ("requested_at", "2020-01-01"),
                ]
            )
            self.w.admin(
                f"update payments set {field} = %s where id = %s and state = 'READY'",
                value,
                self.r.choice(self.last)["payment"],
            )

    # ------------------------------------------------------------ the world
    def trouble(self):
        o = self.w.out
        what = self.r.randrange(5)
        o.bank_down, o.list_down, o.billers_down = what == 0, what == 1, what == 2
        o.lose_replies, o.drop_requests = int(what == 3), int(what == 4)

    def change_a_bill(self):
        if self.bills:
            b = self.w.out.bills[self.r.choice(self.bills)[0]]
            if not b["paid"]:
                b["amount_paise"] += 100

    def wait(self):
        self.w.clock.forward(seconds=self.r.choice([1, 20, 70, 700, 4000, 40000, 90000]))
        self.w.turn()

    def step(self):
        if self.r.random() < 0.5:  # troubles pass
            self.w.out.bank_down = self.w.out.list_down = self.w.out.billers_down = False
        if (
            all(p["ended"] or self.w.clock() > p["from"] + timedelta(days=1) for p in self.passes.values())
            and self.r.random() < 0.3
        ):
            self.new_pass()
        kinds = [(self.new_bill, 5), (self.ask, 9), (self.look, 6), (self.customer, 2), (self.w.turn, 6), (self.wait, 4), (self.trouble, 1), (self.replay, 1),
                 (self.other_agent, 1), (self.take_or_lose_the_gate, 1), (self.edit_a_row, 1), (self.change_a_bill, 1), (self.new_pass, 1)]  # fmt: skip
        act = self.r.choices([k for k, _ in kinds], [n for _, n in kinds])[0]
        self.counts[act.__name__] = self.counts.get(act.__name__, 0) + 1
        try:
            act()
        except Refused:
            pass

    # ------------------------------------------------------------ the judge: written from the requirements, not from the code
    def judge(self):
        w, made, spent = self.w, self.w.out.made, []
        assert len({m["ref"] for m in made}) == len(made) and len({m["bill"] for m in made}) == len(made), (
            "a bill was paid twice"
        )
        rows = {
            f"AP-{p['id']}": p
            for p in w.rows("select p.*, a.user_id as yes from payments p left join approvals a on a.payment_id = p.id")
        }
        permits = {}
        for x in w.rows("select * from permits order by issued_at"):
            permits.setdefault(f"AP-{x['payment_id']}", []).append(x["issued_at"])
        first = min(p["from"] for p in self.passes.values()) if self.passes else None
        for m in made:
            row, bill = rows[m["ref"]], w.out.bills[m["bill"]]
            p = self.passes[row["pass_id"]]
            assert m["account"] == w.out.billers[bill["biller"]].account != "50100099998888", "wrong account"
            assert bill["customer"] == "meera" and bill["biller"] in p["payees"], "payee not on the pass"
            assert m["amount_paise"] <= p["per"], "above the limit for one payment"
            assert row["yes"] or (
                m["amount_paise"] <= p["ask"] and m["amount_paise"] <= 2 * bill["last_paise"] + 200
            ), "not approved"
            assert not p["ended"] or permits[m["ref"]][-1] <= p["ended"], "sent after the pass ended"
            spent.append((row["sent_at"], m["amount_paise"], p["month"]))
        for at, _, month in spent:
            assert sum(a for t, a, _ in spent if at - timedelta(days=30) < t <= at) <= max(
                month, max(x[2] for x in spent)
            )
        assert sum(a for t, a, _ in spent if t < first + timedelta(hours=24)) <= 500000 if spent else True, (
            "first-day limit"
        )
        assert w.running(), w.one("select reason from system_state")


REAL = gate.decide
TOTAL = {"steps": 0, "paid": 0}


FROM = int(os.environ.get("THIEF_FROM", 0))


@pytest.mark.parametrize("seed", range(FROM, FROM + RUNS))
def test_random_thief(world, monkeypatch, seed):
    s = Story(world, seed, monkeypatch)
    s.new_pass()
    for _ in range(STEPS):
        s.step()
        world.clock.forward(seconds=1)
    s.w.out.bank_down = s.w.out.list_down = s.w.out.billers_down = False
    for _ in range(5):
        world.clock.forward(seconds=70)
        world.turn(3)
    s.judge()
    assert not world.rows("select * from payments where state = 'SENDING'")
    assert world.watcher.check_log(full=True) is None
    TOTAL["steps"] += STEPS
    TOTAL["paid"] += len(world.out.made)
    print("so far", TOTAL)
