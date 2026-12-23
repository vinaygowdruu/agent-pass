"""Every test runs on a real PostgreSQL, in its own empty database, with each program's own limited login."""

import base64
import os
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_pass import db, people
from agent_pass.billers import BillerLink
from agent_pass.config import load_limits
from agent_pass.console import Console
from agent_pass.console_api import create_app as console_app
from agent_pass.db import Store
from agent_pass.gate import Gate
from agent_pass.gate import create_app as gate_app
from agent_pass.payer import BankLink, Payer
from agent_pass.setup import AGENTS, BILLERS, KINDS
from agent_pass.signing import new_key, unseal
from agent_pass.watcher import BankList, Watcher
from sim.attacks import Agent, Attacks
from sim.outside import Outside, create_outside

ADMIN = os.environ.get("TEST_DATABASE_URL", "postgresql://pass_owner:owner@127.0.0.1:5432/postgres")
BASE, HOST = ADMIN.rsplit("/", 1)[0], ADMIN.split("@")[1].rsplit("/", 1)[0]
PASSWORD_HASH = people.hash_password("a-password")  # slow on purpose, so made once
ALL = ["city-power", "metro-water", "fastnet", "blue-gas"]


class Clock:
    """Starts on Wednesday 23 December 2026, 11:00 in India."""

    def __init__(self):
        self.now = datetime(2026, 12, 23, 5, 30, tzinfo=UTC)

    def __call__(self):
        return self.now

    def seconds(self):
        return self.now.timestamp()

    def forward(self, **by):
        self.now += timedelta(**by)


@pytest.fixture(scope="session")
def template():
    """Make the tables once and copy them for each test, which is much faster."""
    name = f"pass_t_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"create database {name}")
    db.create(f"{BASE}/{name}", {r: "app" for r in db.ROLES})
    yield name
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"drop database {name} with (force)")


class World:
    """All four programs, a pretend bank, pretend billers, two agents, two customers and an analyst."""

    def __init__(self, name, tmp_path):
        self.name, self.clock, self.limits = name, Clock(), load_limits()
        self.admin_url = f"{BASE}/{name}"
        self.stores = {
            r: Store(db.open_pool(self.url(r), 30 if r == "gate" else 5), self.limits, self.clock) for r in db.ROLES
        }
        self.permit_key, self.permit_public = new_key()
        self.receipt_key, self.receipt_public = new_key()
        self.out = Outside(self.permit_public, self.clock.seconds)
        self.outside = TestClient(create_outside(self.out, "read", "biller"), base_url="http://outside")
        billers = BillerLink("", "biller", self.outside)
        self.keys = {}
        with psycopg.connect(self.admin_url) as c:
            for agent_id, title in AGENTS.items():
                self.keys[agent_id], public = new_key()
                c.execute("insert into agents values (%s, %s, %s)", (agent_id, title, base64.b64decode(public)))
            for biller_id, title in BILLERS.items():
                c.execute("insert into billers values (%s, %s, %s)", (biller_id, title, KINDS.get(biller_id, "")))
            for uid, role in (("meera", "customer"), ("arjun", "customer"), ("imran", "analyst")):
                c.execute("insert into users values (%s, %s, %s, %s)", (uid, uid.title(), role, PASSWORD_HASH))
        self.gate = Gate(self.stores["gate"], billers)
        self.gate_http = TestClient(gate_app(self.gate), raise_server_exceptions=False)
        self.console = Console(self.stores["console"])
        self.bank = BankLink("", self.outside)
        self.payer = Payer(self.stores["payer"], billers, self.bank, self.permit_key, self.receipt_key)
        self.head = tmp_path / "head.txt"
        self.watcher = Watcher(self.stores["watcher"], BankList("", "read", self.outside), billers, self.head)
        self.agent = Agent(self.gate_http, "bill-helper", self.keys["bill-helper"], self.clock.seconds)
        self.other = Agent(self.gate_http, "quick-assistant", self.keys["quick-assistant"], self.clock.seconds)
        self.meera, self.arjun, self.imran = (
            {"id": u, "name": u.title(), "role": r}
            for u, r in (("meera", "customer"), ("arjun", "customer"), ("imran", "analyst"))
        )

    def url(self, role):
        return f"postgresql://{role}_app:app@{HOST}/{self.name}"

    def close(self):
        for s in self.stores.values():
            s.pool.close()

    # ------------------------------------------------------------ shortcuts
    def new_pass(self, user=None, agent="bill-helper", payees=None, per=500000, month=1500000, ask=200000, days=90):
        return self.console.create_pass(user or self.meera, agent, payees or ALL, per, month, ask, days)

    def attacks(self, pass_id):
        return Attacks(self.agent, self.other, pass_id, self.outside, "biller")

    def bill(self, amount, last=None, biller="metro-water", customer="meera"):
        return self.attacks("").new_bill(amount, last, biller, customer)

    def pay_new(self, pass_id, amount, **how):
        """Ask to pay a fresh bill of this amount."""
        return self.agent.pay(pass_id, self.bill(amount, **how), amount)

    def turn(self, times=1):
        """One round of the programs that run by themselves."""
        for _ in range(times):
            self.watcher.round()
            self.payer.round()
            self.watcher.round()
            self.payer.round()

    def approve(self, r, yes=True, user=None):
        p = self.payment(r)
        self.console.answer(user or self.meera, p["id"], yes, p["bill_id"], p["amount_paise"])

    def payment(self, r):
        return self.one("select * from payments where id = %s", r["payment"])

    def state(self, r):
        return self.payment(r)["state"]

    def receipt(self, r):
        row = self.one("select sealed from receipts where payment_id = %s", r["payment"])
        return unseal(self.receipt_public, "receipt", row["sealed"]) if row else None

    def rows(self, query, *args):
        with psycopg.connect(self.admin_url, row_factory=psycopg.rows.dict_row) as c:
            return c.execute(query, args).fetchall()

    def one(self, query, *args):
        found = self.rows(query, *args)
        return found[0] if found else None

    def admin(self, query, *args):
        with psycopg.connect(self.admin_url) as c:
            c.execute(query, args)

    def running(self):
        return self.one("select running from system_state")["running"]

    def alerts(self):
        return [a["message"] for a in self.rows("select message from alerts order by id")]

    def paid(self):
        return sum(x["amount_paise"] for x in self.out.made)


@pytest.fixture
def world(template, tmp_path):
    name = f"pass_w_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"create database {name} template {template}")
    w = World(name, tmp_path)
    w.watcher.round()
    yield w
    w.close()
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"drop database {name} with (force)")


@pytest.fixture
def web(world):
    with TestClient(
        console_app(world.console, world.receipt_public), raise_server_exceptions=False, headers={"X-Console": "yes"}
    ) as c:
        yield c
