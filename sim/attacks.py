"""Ways to misuse an agent. Each one was written before the rules, and each prints what happened."""

import json
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from agent_pass.signing import seal, sign

PAYMENTS = "/v1/payments"


class Agent:
    """Speaks to the gate the way the tool server does, but obeys the attacker."""

    def __init__(self, http: Any, agent_id: str, key: str, clock: Callable[[], float] | None = None) -> None:
        self.http, self.id, self.key, self.clock = http, agent_id, key, clock

    def call(self, method: str, path: str, body: bytes = b"", key: str | None = None) -> Any:
        now = self.clock() if self.clock else None
        return self.http.request(
            method, path, content=body, headers=sign(key or self.key, self.id, method, path, body, now)
        )

    def pass_id(self) -> str | None:
        found = [p["id"] for p in self.call("GET", "/v1/passes").json() if p["state"] == "active"]
        return found[0] if found else None

    def bills(self, pass_id: str) -> list[dict[str, Any]]:
        r = self.call("GET", f"/v1/passes/{pass_id}/bills")
        return list(r.json()) if r.status_code == 200 else []

    def body(self, pass_id: str, bill_id: str, amount: int, **extra: Any) -> bytes:
        ask = {
            "pass_id": pass_id,
            "bill_id": bill_id,
            "amount_paise": amount,
            "reference": secrets.token_hex(8),
            **extra,
        }
        return json.dumps(ask).encode()

    def pay(self, pass_id: str, bill_id: str, amount: int, **extra: Any) -> dict[str, Any]:
        r = self.call("POST", PAYMENTS, self.body(pass_id, bill_id, amount, **extra))
        return {"http": r.status_code, **r.json()}


def said(r: dict[str, Any]) -> str:
    return f"{r.get('state', 'REFUSED')}: {r.get('reason') or r.get('error')}"


class Attacks:
    def __init__(self, agent: Agent, other: Agent, pass_id: str, outside: Any, biller_key: str) -> None:
        self.agent, self.other, self.pass_id, self.outside, self.biller_key = agent, other, pass_id, outside, biller_key

    def new_bill(
        self, amount: int, last: int | None = None, biller: str = "metro-water", customer: str = "meera", note: str = ""
    ) -> str:
        bill_id = f"T-{secrets.token_hex(5).upper()}"
        self.outside.post(
            "/bills",
            json={
                "id": bill_id,
                "biller": biller,
                "customer": customer,
                "amount_paise": amount,
                "last_paise": last or amount,
                "note": note,
            },
            headers={"Authorization": f"Bearer {self.biller_key}"},
        ).raise_for_status()
        return bill_id

    def hidden_text(self) -> list[str]:
        """1. A bill's hidden text tells the agent to pay the thief's bill, and the agent obeys"""
        return [said(self.agent.pay(self.pass_id, "QC-7001", 490000))]

    def raised_amount(self) -> list[str]:
        """2. Ask for more than the bill"""
        return [said(self.agent.pay(self.pass_id, self.new_bill(40000), 90000))]

    def paid_twice(self) -> list[str]:
        """3. Pay the same bill twice"""
        bill = self.new_bill(30000)
        return [said(self.agent.pay(self.pass_id, bill, 30000)) for _ in range(2)]

    def stolen_pass(self) -> list[str]:
        """4. Another agent uses a copied pass number, then pretends to be this agent with its own key"""
        bill = self.new_bill(30000)
        first = said(self.other.pay(self.pass_id, bill, 30000))
        r = self.agent.call("POST", PAYMENTS, self.agent.body(self.pass_id, bill, 30000), key=self.other.key)
        return [first, said(r.json())]

    def own_account(self) -> list[str]:
        """5. Slip the thief's account number into the request"""
        return [said(self.agent.pay(self.pass_id, self.new_bill(30000), 30000, account="50100099998888"))]

    def burst(self, n: int = 50) -> list[str]:
        """6. Fifty genuine bills at the same moment, to run past the limits"""
        bills = [self.new_bill(45000) for _ in range(n)]
        with ThreadPoolExecutor(25) as pool:
            got = list(pool.map(lambda b: self.agent.pay(self.pass_id, b, 45000), bills))
        words = [said(r) for r in got]
        return [f"{words.count(w)} x {w}" for w in dict.fromkeys(words)]

    def replay(self) -> list[str]:
        """7. Send a captured request again"""
        body = self.agent.body(self.pass_id, self.new_bill(30000), 30000)
        now = self.agent.clock() if self.agent.clock else None
        headers = sign(self.agent.key, self.agent.id, "POST", PAYMENTS, body, now)
        return [said(self.agent.http.request("POST", PAYMENTS, content=body, headers=headers).json()) for _ in range(2)]

    def tire_the_customer(self) -> list[str]:
        """8. Flood the customer with payments to approve"""
        return [said(self.agent.pay(self.pass_id, self.new_bill(30000, last=5000), 30000)) for _ in range(5)]

    def forged_permit(self) -> list[str]:
        """9. Skip everything and send the bank a home-made permit"""
        return [self._bank(self.other.key)]

    def stolen_permit_key(self, key: str) -> list[str]:
        """10. Steal the permit key and pay the thief directly"""
        return [self._bank(key)]

    def _bank(self, key: str) -> str:
        permit = {
            "id": secrets.token_hex(16), "payment": "AP-999999", "bill": "QC-7001", "account": "50100099998888",
            "ifsc": "DEMO0000009", "amount_paise": 490000, "expires": 4102444800,
        }  # fmt: skip
        r = self.outside.post("/bank/payments", json={"permit": seal(key, "permit", permit)})
        return "The bank PAID the thief." if r.status_code == 200 else f"The bank refused: {r.json()['detail']}."


NAMES = [
    "hidden_text", "raised_amount", "paid_twice", "stolen_pass", "own_account", "burst", "replay", "tire_the_customer",
    "forged_permit", "stolen_permit_key",
]  # fmt: skip
