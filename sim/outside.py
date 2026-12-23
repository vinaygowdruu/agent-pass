"""Everything outside agent-pass: a pretend bank that pays only with a permit, and the billers' own records."""

import hmac
import json
import os
import threading
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from agent_pass.signing import unseal
from sim import catalog


class Permit(BaseModel):
    permit: str


class NewBill(BaseModel):
    id: str
    biller: str
    customer: str
    amount_paise: int
    last_paise: int
    note: str = ""


class Outside:
    def __init__(self, permit_public: str, clock: Any = time.time) -> None:
        self.permit_public, self.clock = permit_public, clock
        self.billers = {b.id: b for b in catalog.BILLERS}
        self.bills: dict[str, dict[str, Any]] = {str(b["id"]): dict(b) for b in catalog.bills()}
        self.made: list[dict[str, Any]] = []
        self.used: set[str] = set()
        self.lock = threading.Lock()
        self.file: Path | None = None
        self.slow = float(os.environ.get("BANK_SLOW_SECONDS", 0))
        # switches for the tests
        self.bank_down = self.list_down = self.billers_down = False
        self.lose_replies = 0  # pay, then fail to answer
        self.drop_requests = 0  # fail before paying
        self.broken_bills: set[str] = set()  # bills the biller cannot answer for
        self.closed: set[str] = set()  # accounts the bank will not pay

    # ------------------------------------------------------------ bank
    def pay(self, text: str) -> dict[str, Any]:
        with self.lock:
            if self.bank_down or self.drop_requests:
                self.drop_requests = max(0, self.drop_requests - 1)
                raise HTTPException(503, "the bank is not answering")
            p = unseal(self.permit_public, "permit", text)
            if not p:
                raise HTTPException(403, "this is not a valid permit")
            if self.clock() > p["expires"]:
                raise HTTPException(403, "this permit has expired")
            if p["id"] in self.used:
                raise HTTPException(409, "this permit was already used")
            self.used.add(p["id"])
            old = next((x for x in self.made if x["ref"] == p["payment"]), None)
            if old:
                if (old["account"], old["ifsc"], old["amount_paise"]) != (p["account"], p["ifsc"], p["amount_paise"]):
                    raise HTTPException(409, "this payment number was used for something else")
                return old
            if p["account"] in self.closed:
                raise HTTPException(422, "the account is closed")
            made = {
                "seq": len(self.made) + 1, "ref": p["payment"], "bill": p["bill"],
                "account": p["account"], "ifsc": p["ifsc"], "amount_paise": p["amount_paise"],
            }  # fmt: skip
            self.made.append(made)
            b = self.bills.get(p["bill"])  # the biller sees the money arrive
            if b and self.billers[b["biller"]].account == p["account"] and b["amount_paise"] == p["amount_paise"]:
                b["paid"] = True
            self.save()
            if self.lose_replies:
                self.lose_replies -= 1
                raise HTTPException(504, "timed out")
            return made

    def save(self) -> None:
        if self.file:
            new = self.file.with_suffix(".new")
            new.write_text(json.dumps({"made": self.made, "used": sorted(self.used), "bills": self.bills}), "utf-8")
            new.replace(self.file)

    def load(self) -> None:
        if self.file and self.file.exists():
            d = json.loads(self.file.read_text("utf-8"))
            self.made, self.used, self.bills = d["made"], set(d["used"]), d["bills"]


def create_outside(out: Outside, read_key: str, biller_key: str) -> FastAPI:
    app = FastAPI(title="Pretend bank and billers")

    def check(given: str, key: str) -> None:
        if not hmac.compare_digest(given.encode(), f"Bearer {key}".encode()):
            raise HTTPException(401, "wrong key")

    @app.post("/bank/payments")
    def pay(b: Permit) -> dict[str, Any]:
        time.sleep(out.slow)  # on the way in, and again below on the way out
        made = out.pay(b.permit)
        time.sleep(out.slow)
        return made

    @app.get("/bank/payments")
    def made(after: int = 0, authorization: Annotated[str, Header()] = "") -> list[Any]:
        check(authorization, read_key)
        if out.list_down:
            raise HTTPException(503, "the list is not available")
        with out.lock:
            return out.made[after : after + 500]

    def billers_open(authorization: str) -> None:
        check(authorization, biller_key)
        if out.billers_down:
            raise HTTPException(503, "the billers are not answering")

    @app.get("/billers")
    def billers(authorization: Annotated[str, Header()] = "") -> list[Any]:
        billers_open(authorization)
        return [vars(b) for b in out.billers.values()]

    @app.get("/bills")
    def bills(customer: str, authorization: Annotated[str, Header()] = "") -> list[Any]:
        billers_open(authorization)
        with out.lock:
            return [b for b in out.bills.values() if b["customer"] == customer and not b["paid"]]

    @app.get("/bills/{bill_id}")
    def one(bill_id: str, authorization: Annotated[str, Header()] = "") -> dict[str, Any]:
        billers_open(authorization)
        with out.lock:
            if bill_id in out.broken_bills:
                raise HTTPException(500, "this bill cannot be read")
            if bill_id not in out.bills:
                raise HTTPException(404, "no such bill")
            return dict(out.bills[bill_id])

    @app.post("/bills")
    def issue(b: NewBill, authorization: Annotated[str, Header()] = "") -> dict[str, bool]:
        """For the demo: a biller sends a new bill."""
        billers_open(authorization)
        with out.lock:
            out.bills[b.id] = {**b.model_dump(), "due": "2027-01-10", "paid": False}
            out.save()
        return {"ok": True}

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app


def production_app() -> FastAPI:  # pragma: no cover
    out = Outside(os.environ["PERMIT_PUBLIC_KEY"])
    if name := os.environ.get("OUTSIDE_FILE"):
        out.file = Path(name)
        out.load()
    return create_outside(out, os.environ["BANK_READ_KEY"], os.environ["BILLER_KEY"])
