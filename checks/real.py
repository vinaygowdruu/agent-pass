"""Runs the four real programs and the pretend outside world on this computer, against a real PostgreSQL (Linux only)."""

import base64
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2 as httpx
import psycopg

from agent_pass import db
from agent_pass.config import load_limits
from agent_pass.setup import AGENTS, BILLERS, KINDS
from agent_pass.signing import new_key
from sim.attacks import Agent

ROOT = Path(__file__).resolve().parent.parent
ADMIN = os.environ.get("TEST_DATABASE_URL", "postgresql://pass_owner:owner@127.0.0.1:5432/postgres")
BASE, HOST = ADMIN.rsplit("/", 1)[0], ADMIN.split("@")[1].rsplit("/", 1)[0]
GATE, OUT = 8161, 8162
BIG = 10**12


class Real:
    """With `roomy`, the limits are far away, so that only the thing being measured matters."""

    def __init__(self, roomy: dict[str, int] | None = None) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.name = f"pass_real_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f"create database {self.name}")
        self.admin_url = f"{BASE}/{self.name}"
        db.create(self.admin_url, {r: "app" for r in db.ROLES})
        permit, permit_public = new_key()
        receipt, _ = new_key()
        self.keys = {}
        with psycopg.connect(self.admin_url) as c:
            for agent_id, title in AGENTS.items():
                self.keys[agent_id], public = new_key()
                c.execute("insert into agents values (%s, %s, %s)", (agent_id, title, base64.b64decode(public)))
            for biller_id, title in BILLERS.items():
                c.execute("insert into billers values (%s, %s, %s)", (biller_id, title, KINDS.get(biller_id, "")))
            c.execute("insert into users values ('meera', 'Meera', 'customer', 'x:x')")
        limits = {**vars(load_limits()), **(roomy or {})}
        (self.dir / "settings.yaml").write_text(json.dumps(limits))
        self.env = {
            **os.environ, "PYTHONPATH": f"{ROOT / 'src'}:{ROOT}", "SETTINGS_FILE": str(self.dir / "settings.yaml"),
            "OUTSIDE_URL": f"http://127.0.0.1:{OUT}", "BILLER_KEY": "biller", "BANK_READ_KEY": "read",
            "PERMIT_PRIVATE_KEY": permit, "PERMIT_PUBLIC_KEY": permit_public, "RECEIPT_PRIVATE_KEY": receipt,
            "OUTSIDE_FILE": str(self.dir / "outside.json"), "LOG_HEAD_FILE": str(self.dir / "head.txt"),
        }  # fmt: skip
        self.running: dict[str, subprocess.Popen[bytes]] = {}
        self.gate = httpx.Client(base_url=f"http://127.0.0.1:{GATE}", timeout=20)
        self.outside = httpx.Client(base_url=f"http://127.0.0.1:{OUT}", timeout=20)
        self.agent = Agent(self.gate, "bill-helper", self.keys["bill-helper"])

    def start(self, *names: str) -> None:
        web = [
            sys.executable,
            "-m",
            "uvicorn",
            "--no-access-log",
            "--log-level",
            "warning",
            "--host",
            "127.0.0.1",
            "--factory",
        ]
        what = {
            "outside": [*web, "sim.outside:production_app", "--port", str(OUT)],
            "gate": [*web, "agent_pass.gate:production_app", "--port", str(GATE)],
            "payer": [sys.executable, "-m", "agent_pass.payer"],
            "watcher": [sys.executable, "-m", "agent_pass.watcher"],
        }
        for n in names or what:
            log = (self.dir / f"{n}.log").open("ab")
            env = {**self.env, "DATABASE_URL": f"postgresql://{n}_app:app@{HOST}/{self.name}"}
            self.running[n] = subprocess.Popen(what[n], cwd=ROOT, env=env, stdout=log, stderr=log)
        for n, port in (("outside", OUT), ("gate", GATE)):
            if n in self.running:
                self.wait_for(port)

    def wait_for(self, port: int) -> None:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise SystemExit(f"nothing answers on port {port}; logs in {self.dir}")

    def kill(self, name: str) -> None:
        self.running[name].send_signal(signal.SIGKILL)
        self.running[name].wait()

    def new_pass(self, days_old: int = 2) -> str:
        """Written straight into the database, because the console is not part of these checks."""
        now = datetime.now(UTC)
        with psycopg.connect(self.admin_url) as c:
            c.execute(
                "insert into passes (id, customer_id, agent_id, per_payment_paise, month_paise, approval_above_paise, created_at, ends_at) values ('PASS-REAL', 'meera', 'bill-helper', %s, %s, %s, %s, %s)",
                (BIG, BIG, BIG, now - timedelta(days=days_old), now + timedelta(days=30)),
            )
            for b in BILLERS:
                if b != "quickcash":
                    c.execute("insert into pass_payees values ('PASS-REAL', %s)", (b,))
        return "PASS-REAL"

    def bill(self, n: int, amount: int) -> str:
        bill_id = f"R-{n}"
        self.outside.post(
            "/bills",
            json={
                "id": bill_id,
                "biller": "metro-water",
                "customer": "meera",
                "amount_paise": amount,
                "last_paise": amount,
            },
            headers={"Authorization": "Bearer biller"},
        ).raise_for_status()
        return bill_id

    def one(self, query: str, *args: object) -> tuple[object, ...]:
        with psycopg.connect(self.admin_url) as c:
            row = c.execute(query, args or None).fetchone()  # type: ignore[arg-type]
            assert row
            return row

    def end(self) -> None:
        for p in self.running.values():
            p.kill()
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f"drop database {self.name} with (force)")
