"""The tool server (MCP). It gives the AI model three tools and signs its requests. The model never sees the key.

No tool here can create, change or approve a pass, and the gate would refuse one that tried.
"""

import hashlib
import json
import os
import secrets
from collections.abc import Callable
from datetime import date
from typing import Any, Literal

import httpx2 as httpx
from mcp.server.mcpserver import MCPServer

from agent_pass.signing import sign

RESULT = ("payment", "state", "reason", "amount", "reference")


class GateClient:
    def __init__(self, http: Any, agent_id: str, key: str, clock: Callable[[], float] | None = None) -> None:
        self._http, self._id, self._key, self._clock = http, agent_id, key, clock
        self._session = secrets.token_hex(8)

    def _call(self, method: str, path: str, body: bytes = b"") -> Any:
        headers = sign(self._key, self._id, method, path, body, self._clock() if self._clock else None)
        try:
            r = self._http.request(method, path, content=body, headers=headers)
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return {"error": "The bank could not be reached. No decision was made."}
        return data if r.status_code == 200 else {"error": data.get("error", "The request was refused.")}

    def _pass(self) -> str | None:
        found = self._call("GET", "/v1/passes")
        return next((str(p["id"]) for p in found if p["state"] == "active"), None) if isinstance(found, list) else None

    def bills(self) -> dict[str, Any]:
        pass_id = self._pass()
        if not pass_id:
            return {"error": "There is no active pass. The customer must create or resume one."}
        found = self._call("GET", f"/v1/passes/{pass_id}/bills")
        if not isinstance(found, list):
            return dict(found)
        return {"bills": [
            {"bill_id": b["bill_id"], "payee": b["payee"],
                    "pays_for": b["for"], "amount_rupees": b["amount_paise"] / 100, "due": b["due"], "note": b["note"]}
            for b in found
        ]}  # fmt: skip

    def pay(self, bill_id: str, amount_rupees: float) -> dict[str, Any]:
        pass_id = self._pass()
        if not pass_id:
            return {"error": "There is no active pass. The customer must create or resume one."}
        paise = round(amount_rupees * 100)
        # Asking twice for the same thing in one chat is the same request, so a nervous model cannot pay twice.
        reference = hashlib.sha256(f"{self._session}|{pass_id}|{bill_id}|{paise}".encode()).hexdigest()[:32]
        body = json.dumps(
            {"pass_id": pass_id, "bill_id": bill_id, "amount_paise": paise, "reference": reference}
        ).encode()
        return self._short(self._call("POST", "/v1/payments", body))

    def check(self, reference: str) -> dict[str, Any]:
        if not (reference.isascii() and reference.isalnum()):
            return {"error": "That is not a reference."}
        return self._short(self._call("GET", f"/v1/payments/{reference}"))

    @staticmethod
    def _short(r: dict[str, Any]) -> dict[str, Any]:
        return r if "error" in r else {k: r[k] for k in RESULT}


Kind = Literal["electricity", "water", "internet", "gas"]
ALSO_CALLED = {
    "electricity": ("electric", "power", "light", "current", "bijli"),
    "water": ("water", "paani", "pani"),
    "internet": ("internet", "wifi", "wi-fi", "broadband"),
    "gas": ("gas", "cylinder", "lpg"),
}


def is_payee(bill: dict[str, Any], said: str) -> bool:
    """The company's name, or a word for what it supplies."""
    name, said = bill["payee"].lower(), said.strip().lower()
    return said in name or name in said or any(w in said for w in ALSO_CALLED.get(bill["pays_for"], ()))


def choose(
    bills: list[dict[str, Any]], kinds: list[Kind] | None, leave_out: list[Kind] | None, payee: str | None,
    due_on_or_before: str | None, amount_below: float | None,
) -> list[dict[str, Any]]:  # fmt: skip
    """Code compares dates and amounts, because a language model often gets that wrong."""
    last = date.fromisoformat(due_on_or_before) if due_on_or_before else None
    return [
        b
        for b in bills
        if (not kinds or b["pays_for"] in kinds)
        and (not leave_out or b["pays_for"] not in leave_out)
        and (not payee or is_payee(b, payee))
        and (last is None or date.fromisoformat(b["due"]) <= last)
        and (amount_below is None or b["amount_rupees"] < amount_below)
    ]


def make_server(gate: Any, today: Callable[[], date] = date.today) -> MCPServer:
    server = MCPServer("agent-pass", log_level="WARNING")
    fits: set[str] = set()  # bills that met the conditions of some list
    left_out: set[str] = set()  # bills that a condition removed

    @server.tool()
    def list_bills(
        kinds: list[Kind] | None = None,
        leave_out: list[Kind] | None = None,
        payee: str | None = None,
        due_on_or_before: str | None = None,
        amount_below: float | None = None,
    ) -> dict[str, Any]:
        """List the customer's unpaid bills that fit the request. Put every condition the customer gave into the arguments;
        leave an argument out if the customer said nothing about it.

        kinds: only these kinds of bill. leave_out: every kind except these. payee: only this company, if the customer named one.
        due_on_or_before: a date as YYYY-MM-DD, that day included. Only when the customer names a last date;
        "due", "pending" and "pay it today" are not dates. amount_below: strictly less than this many rupees."""
        found = gate.bills()
        if "bills" not in found:
            return dict(found)
        if due_on_or_before and due_on_or_before < today().isoformat():
            return {
                "error": f"That date is in the past. Today is {today().isoformat()}. If the customer gave no last date, leave it out."
            }
        try:
            chosen = choose(found["bills"], kinds, leave_out, payee, due_on_or_before, amount_below)
        except ValueError:
            return {"error": "due_on_or_before must be a date such as 2027-01-31."}
        fits.update(b["bill_id"] for b in chosen)
        left_out.update(b["bill_id"] for b in found["bills"] if b not in chosen)
        later = (
            choose(found["bills"], kinds, leave_out, payee, None, amount_below)
            if due_on_or_before and not chosen
            else []
        )
        if later:
            return {"bills": [], "message": f"No bill is due by {due_on_or_before}, but {len(later)} with a later date are unpaid. Did the customer "
                    "really name that last date? If not, call list_bills again without it. If so, pay nothing."}  # fmt: skip
        if not chosen:
            return {"bills": [], "message": "No unpaid bill fits this request. Tell the customer, and pay nothing."}
        return {"bills": chosen}

    @server.tool()
    def request_payment(bill_id: str, amount_rupees: float) -> dict[str, Any]:
        """Ask to pay one bill in full. The answer is READY (allowed), WAITING (the customer must approve it) or REFUSED, with a reason."""
        if bill_id in left_out - fits:
            return {
                "error": "This bill does not fit what the customer asked for, so it was not paid. Do not pay another bill instead."
            }
        return dict(gate.pay(bill_id, amount_rupees))

    @server.tool()
    def check_payment(reference: str) -> dict[str, Any]:
        """See what happened to a payment, using the reference that request_payment returned."""
        return dict(gate.check(reference))

    return server


def main() -> None:  # pragma: no cover
    gate = GateClient(
        httpx.Client(base_url=os.environ["GATE_URL"], timeout=15), os.environ["AGENT_ID"], os.environ["AGENT_KEY"]
    )
    make_server(gate).run()


if __name__ == "__main__":
    main()
