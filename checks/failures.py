"""Kill and freeze the real programs while payments run: python -m checks.failures [payments]

Every allowed payment must reach the biller exactly once, and nothing may be stopped by a false alarm.
"""

import json
import random
import signal
import sys
import threading
import time
from pathlib import Path

import httpx2 as httpx

from agent_pass.signing import sign
from checks.real import Real
from sim.attacks import PAYMENTS

QUICK = {
    "requests_per_minute": 10**6,
    "waiting_most": 10**6,
    "first_day_paise": 10**15,
    "permit_tries": 99,
    "permit_seconds": 4,
    "permit_grace_seconds": 1,
    "bank_check_max_age_seconds": 5,
}


def main(count: int) -> int:
    real, r = Real(QUICK), random.Random(7)
    real.env["BANK_SLOW_SECONDS"] = "0.12"  # so that crashes land in the middle of payments
    done, events = threading.Event(), {"kills": 0, "freezes": 0}
    try:
        pass_id = real.new_pass()
        real.start()
        bills = [(real.bill(i, 1000 + i), 1000 + i) for i in range(count)]

        def trouble() -> None:
            while not done.wait(r.uniform(0.1, 0.7)):
                name = r.choice(["payer", "payer", "watcher", "gate", "outside"])
                if name == "payer" and r.random() < 0.12:
                    real.running[name].send_signal(signal.SIGSTOP)  # long enough for its permit to end
                    done.wait(6)
                    real.running[name].send_signal(signal.SIGCONT)
                    events["freezes"] += 1
                else:
                    real.kill(name)
                    done.wait(r.uniform(0, 0.8))
                    real.start(name)
                    events["kills"] += 1

        t = threading.Thread(target=trouble)
        t.start()
        lost = 0
        for bill, amount in bills:
            body = real.agent.body(pass_id, bill, amount)
            while True:  # no answer: ask again with the same reference, as the tool server would
                try:
                    a = real.gate.post(
                        PAYMENTS, content=body, headers=sign(real.agent.key, "bill-helper", "POST", PAYMENTS, body)
                    )
                    if a.status_code == 200:
                        assert a.json()["state"] != "REFUSED", a.json()
                        break
                except httpx.HTTPError:
                    pass
                lost += 1
                time.sleep(0.2)
            time.sleep(0.35)
        done.set()
        t.join()
        for name, p in list(real.running.items()):
            if p.poll() is not None:
                real.start(name)
        began = time.time()
        while time.time() - began < 180 and real.one("select count(*) from payments where state not in ('PAID')")[0]:
            time.sleep(0.5)
        made = real.outside.get("/bank/payments", headers={"Authorization": "Bearer read"}).json()
        if len(made) == 500:
            raise SystemExit("use fewer than 500 payments")
        result = {
            "payments": count, **events, "answers_lost_and_asked_again": lost,
            "permits_made": real.one("select count(*) from permits")[0],
            "marked_paid": real.one("select count(*) from payments where state = 'PAID'")[0],
            "money_moves_at_the_bank": len(made), "bills_paid_twice": len(made) - len({m["bill"] for m in made}),
            "false_alarms": 0 if real.one("select running from system_state")[0] else 1,
        }  # fmt: skip
        print(json.dumps(result, indent=1))
        if real.one("select reason from system_state")[0] != "First start":
            print(real.one("select reason from system_state"))
        Path("docs/results").mkdir(exist_ok=True)
        Path("docs/results/failures.json").write_text(json.dumps(result, indent=1) + "\n")
        good = (
            result["marked_paid"] == result["money_moves_at_the_bank"] == count
            and not result["bills_paid_twice"]
            and not result["false_alarms"]
        )
        print("good" if good else "PROBLEM")
        return 0 if good else 1
    finally:
        done.set()
        real.end()


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 150))
