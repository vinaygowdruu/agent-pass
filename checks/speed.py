"""How long a decision takes, measured from outside: python -m checks.speed [past payments] [seconds at each rate]"""

import json
import sys
import threading
import time
from pathlib import Path

import httpx2 as httpx
import psycopg

from checks.real import Real

ROOMY = {"requests_per_minute": 10**6, "waiting_most": 10**6, "first_day_paise": 10**15, "permit_tries": 9}


def main(past: int, seconds: int) -> None:
    real = Real(ROOMY)
    try:
        pass_id = real.new_pass(days_old=60)
        with psycopg.connect(real.admin_url) as c:
            c.execute(
                """insert into payments (agent_id, reference, pass_id, customer_id, bill_id, biller_id, amount_paise, req_path, req_time, req_nonce,
                     req_signature, req_body, state, requested_at, sent_at, ended_at)
                   select 'bill-helper', 'old-' || n, %s, case when n %% 100 = 0 then 'meera' else 'someone-' || n %% 1000 end, 'OLD-' || n, 'metro-water', 1000,
                     '', '', '', '', '', case when n %% 3 = 0 then 'REFUSED' else 'PAID' end, t, t, t
                   from (select n, now() - random() * interval '60 days' as t from generate_series(1, %s) n) x""",
                (pass_id, past),
            )
            c.execute("update payments set has_receipt = true")
            c.execute("insert into receipts select id, 'old', now() from payments")
        with psycopg.connect(real.admin_url, autocommit=True) as c:
            c.execute("vacuum analyze")
        real.start("outside", "gate", "payer", "watcher")
        n, results = 0, []
        for rate in (5, 20, 50):
            bills = [(real.bill(n + i, 100 + i), 100 + i) for i in range(rate * seconds)]
            n += len(bills)
            took: list[float] = []
            states: list[str] = []

            def ask(bill: str, amount: int, took: list[float] = took, states: list[str] = states) -> None:
                began = time.perf_counter()
                r = real.agent.pay(pass_id, bill, amount)
                took.append((time.perf_counter() - began) * 1000)
                states.append(str(r.get("state", r)))

            threads, began = [], time.perf_counter()
            for i, (bill, amount) in enumerate(bills):
                time.sleep(max(0, began + i / rate - time.perf_counter()))
                t = threading.Thread(target=ask, args=(bill, amount))
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            took.sort()
            line = {
                "a_second": rate,
                "requests": len(took),
                "half_under_ms": round(took[len(took) // 2], 1),
                "95_of_100_under_ms": round(took[int(len(took) * 0.95)], 1),
                "slowest_ms": round(took[-1], 1),
                "allowed": states.count("READY"),
            }
            print(line, flush=True)
            results.append(line)
        began = time.perf_counter()
        while (
            time.perf_counter() - began < 240
            and real.one("select count(*) from payments where state in ('READY','SENDING')")[0]
        ):
            time.sleep(0.2)
        left = real.one("select count(*) from payments where state in ('READY','SENDING')")[0]
        paid = real.one(
            "select count(*), extract(epoch from max(ended_at) - min(requested_at)) from payments where reference not like 'old-%' and state = 'PAID'"
        )
        end = {
            "paid": paid[0],
            "not_finished": left,
            "seconds_from_first_request_to_last_payment": round(float(str(paid[1]))),
        }
        print(end)
        Path("docs/results").mkdir(exist_ok=True)
        Path(f"docs/results/speed-{past}.json").write_text(
            json.dumps({"past_payments": past, "rates": results, "end": end}, indent=1) + "\n"
        )
    finally:
        real.end()


if __name__ == "__main__":
    httpx.Client()
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 200_000, int(sys.argv[2]) if len(sys.argv) > 2 else 20)
