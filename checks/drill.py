"""Practise the incidents in docs/runbook.md on the shipped containers, with the runbook's own commands.

docker build --target app -t agent-pass . && python3 checks/drill.py
"""

import re
import sys
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from smoke import FOLDER, Person, compose, installed, up  # noqa: E402

BEGAN = time.time()
PAYEES = ["city-power", "metro-water", "fastnet", "blue-gas"]


def note(text: str) -> None:
    print(f"{time.time() - BEGAN:6.1f} s  {text}", flush=True)


def must(ok: object, what: str) -> None:
    if not ok:
        sys.exit(f"FAILED {what}\n{compose('logs', '--tail', '30')}")
    note(what)


def ops(*what: str) -> str:
    return compose("run", "--rm", "-T", "ops", *what)


def play(*what: str, **stolen: str) -> str:
    """With `stolen`, the thief still uses an old key."""
    old = [x for k, v in stolen.items() for x in ("-e", f"{k}={v}")]
    return compose("run", "--rm", "-T", *old, "play", *what)


class Drill:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = env
        self.meera, self.imran = Person("meera", env["PASSWORD_MEERA"]), Person("imran", env["PASSWORD_IMRAN"])
        self.new_pass()

    def new_pass(self) -> None:
        self.meera(
            "/passes",
            {"agent_id": "bill-helper", "payees": PAYEES, "per_payment_paise": 500000, "month_paise": 1500000,
             "approval_above_paise": 200000, "days": 90},
        )  # fmt: skip

    def put(self, text: str) -> None:
        """What the runbook asks for: replace the printed lines in .env."""
        file = FOLDER / "env"
        for k, v in re.findall(r"^([A-Z_]+)=(\S+)$", text, re.M):
            self.env[k] = v
            file.write_text(re.sub(rf"(?m)^{k}=.*$", lambda _, k=k, v=v: f"{k}={v}", file.read_text()))

    def paid(self) -> int:
        return len([h for h in self.meera("/view")["history"] if h["state"] == "PAID"])

    def running(self) -> bool:
        return bool(self.imran("/view")["running"])

    def wait(self, what: str, true: object, seconds: int = 45) -> None:
        for _ in range(seconds * 4):
            if true():  # type: ignore[operator]
                note(what)
                return
            time.sleep(0.25)
        must(False, what)

    def pay(self, rupees: str = "100") -> str:
        """A genuine bill is asked for and paid."""
        before, said = self.paid(), play("pay", rupees)
        must("READY" in said, "a genuine request is allowed")
        self.wait("and paid once", lambda: self.paid() == before + 1)
        return said.split()[0]

    # ------------------------------------------------------------ the incidents, by their letter in the runbook
    def a_stolen_agent_key(self) -> None:
        note("--- A. an agent's key is stolen")
        old = self.env["BILL_HELPER_PRIVATE_KEY"]
        for n in ("1", "1", "2", "2", "1"):
            play("attack", n)
        must(self.meera("/view")["passes"][0]["state"] == "paused", "the pass was paused after five refusals")
        text = ops("report")
        must("3 x bill-helper, P03" in text and "paused a pass" in text, "the report shows what was tried")
        self.imran("/agents/bill-helper/suspend", {})
        self.put(ops("new-agent-key", "bill-helper", "vinay"))
        self.imran("/agents/bill-helper/restore", {})
        self.meera(f"/passes/{self.meera('/view')['passes'][0]['id']}/resume", {})
        before = len(self.meera("/view")["history"])
        play_old = "import os, httpx2; from sim.attacks import Agent; print(Agent(httpx2.Client(base_url=os.environ['GATE_URL']), 'bill-helper', os.environ['OLD']).call('GET', '/v1/passes').status_code)"
        said = compose("run", "--rm", "-T", "-e", f"OLD={old}", "--entrypoint", "python", "play", "-c", play_old)
        must("401" in said and len(self.meera("/view")["history"]) == before, "the thief's old key is refused")
        self.pay()

    def b_stolen_permit_key(self) -> None:
        note("--- B. the permit key is stolen")
        old = self.env["PERMIT_PRIVATE_KEY"]
        play("attack", "10")
        began = time.time()
        self.wait("everything stopped", lambda: not self.running())
        note(f"noticed within {time.time() - began:.1f} s of the thief's command ending")
        text = ops("report")
        print("\n".join(x for x in text.splitlines() if "bank's number" in x or "MONEY" in x))
        must("₹4,900, account ending 8888" in text and "bill QC-7001" in text, "the report has what the bank needs")
        self.put(ops("new-permit-key", "vinay"))
        up()
        must("refused" in play("attack", "10", PERMIT_PRIVATE_KEY=old), "the bank refuses the old key")
        self.imran("/restart", {})
        self.pay()

    def c_lost_log_copy(self) -> None:
        note("--- C. the outside copy of the log is lost")
        compose("exec", "-T", "watcher", "rm", "/log-head/head.txt")
        self.wait("everything stopped", lambda: not self.running(), 60)
        must("copy is missing" in self.imran("/view")["reason"], "the screen says why")
        said = compose("run", "--rm", "-T", "watcher", "python", "-m", "agent_pass.watcher", "new-log-copy")
        must("new copy was started" in said, "a new copy was started")
        self.imran("/restart", {})
        time.sleep(35)
        must(self.running() and not self.imran("/view")["warning"], "still running after the next check")

    def d_bank_list_restarts(self) -> None:
        note("--- D. the bank's list starts again from 1")
        compose("stop", "outside")
        empty = "import json, pathlib; p = pathlib.Path('/outside/records.json'); d = json.loads(p.read_text()); d['made'] = []; p.write_text(json.dumps(d))"
        compose("run", "--rm", "-T", "--no-deps", "outside", "python", "-c", empty)
        up("outside")
        self.wait("everything stopped", lambda: not self.running())
        must("no longer shows" in self.imran("/view")["reason"], "the screen says why")
        ops("new-bank-list", "vinay")
        self.imran("/restart", {})
        self.pay()

    def e_part_is_down(self) -> None:
        note("--- E. the part that pays is down")
        compose("kill", "payer")
        before = self.paid()
        must("READY" in play("pay", "100") and self.paid() == before, "a payment waits, and no money leaves")
        up()
        self.wait("it is paid once the part is back", lambda: self.paid() == before + 1)
        self.wait("and the warning is gone", lambda: not self.meera("/view")["warning"])

    def f_stolen_login(self) -> None:
        note("--- F. a customer's login is stolen")
        old = self.env["PASSWORD_MEERA"]
        self.put(ops("new-password", "meera", "vinay"))
        for what in (lambda: self.meera("/view"), lambda: Person("meera", old)):
            try:
                what()
            except urllib.error.HTTPError as e:
                must(e.code == 401, "the old login is refused")
            else:
                must(False, "the old login is refused")
        self.meera = Person("meera", self.env["PASSWORD_MEERA"])
        must(not self.meera("/view")["passes"], "the passes made with it are gone")
        self.new_pass()
        self.pay()

    def g_restore(self) -> None:
        note("--- G. the database is lost, and an old backup is restored")
        dump = ["pg_dump", "-U", "pass_owner", "-d", "pass", "-Fc", "-f", "/tmp/pass.dump"]
        compose("exec", "-T", "db", *dump)
        compose("cp", "db:/tmp/pass.dump", str(FOLDER / "pass.dump"))
        lost = [self.pay(), self.pay()]
        self.meera(f"/passes/{self.meera('/view')['passes'][0]['id']}/revoke", {})
        note("two payments were made and the pass was revoked, after the backup")
        compose("stop", "gate", "console", "payer", "watcher")
        compose("cp", str(FOLDER / "pass.dump"), "db:/tmp/pass.dump")
        compose("exec", "-T", "db", "pg_restore", "-U", "pass_owner", "-d", "pass", "--clean", "--if-exists", "/tmp/pass.dump")  # fmt: skip
        ops("after-restore", "vinay")
        compose("run", "--rm", "-T", "watcher", "python", "-m", "agent_pass.watcher", "new-log-copy")
        up("watcher")
        time.sleep(10)
        text = ops("report")
        lines = [x for x in text.splitlines() if "bank's number" in x and "AP-9" not in x]
        print("\n".join(lines))
        must(all(any(b in x for x in lines) for b in lost), "the report lists both payments the backup missed")
        up()
        self.meera, self.imran = (
            Person("meera", self.env["PASSWORD_MEERA"]),
            Person("imran", self.env["PASSWORD_IMRAN"]),
        )
        must(not self.meera("/view")["passes"], "the revoked pass did not come back to life")
        self.imran("/restart", {})
        self.new_pass()
        self.pay()
        time.sleep(35)
        must(self.running() and not self.imran("/view")["warning"], "still running after the next log check")


def main() -> None:
    with installed() as env:
        d = Drill(env)
        d.pay()
        for incident in (
            d.a_stolen_agent_key, d.b_stolen_permit_key, d.c_lost_log_copy, d.d_bank_list_restarts,
            d.e_part_is_down, d.f_stolen_login, d.g_restore,
        ):  # fmt: skip
            incident()
        note("All incidents were handled with the runbook's commands.")


if __name__ == "__main__":
    main()
