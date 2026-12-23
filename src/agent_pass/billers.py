"""The billers' own records. Amounts and accounts come from here, never from the agent."""

import re
from dataclasses import dataclass
from typing import Any

import httpx2 as httpx

from agent_pass.db import Refused

MOST = 10**13  # paise


class BadRecord(ValueError):
    pass


def clean(text: Any, most: int = 80) -> str:
    """Printable text only. Everything from outside goes through this before it is stored."""
    return re.sub(r"\s+", " ", "".join(ch if ch.isprintable() else " " for ch in str(text)))[:most].strip()


@dataclass(frozen=True)
class Biller:
    id: str
    name: str
    account: str
    ifsc: str


@dataclass(frozen=True)
class Bill:
    id: str
    biller: str
    customer: str
    amount_paise: int
    last_paise: int
    due: str
    note: str
    paid: bool

    @staticmethod
    def read(raw: Any) -> "Bill":
        try:
            amount, last, paid = raw["amount_paise"], raw["last_paise"], raw["paid"]
            if type(amount) is not int or type(last) is not int or type(paid) is not bool:
                raise BadRecord("wrong type")
            if not 0 < amount <= MOST or not 0 <= last <= MOST:
                raise BadRecord("amount out of range")
            id_, biller, customer = (clean(raw[k], 40) for k in ("id", "biller", "customer"))
            return Bill(
                id_,
                biller,
                customer,
                amount,
                last,
                clean(raw.get("due", ""), 10),
                clean(raw.get("note", ""), 400),
                paid,
            )
        except (KeyError, TypeError) as e:
            raise BadRecord("a field is missing") from e


class BillerLink:
    def __init__(self, url: str, key: str, client: Any = None) -> None:
        self._http = client or httpx.Client(base_url=url, timeout=5)
        self._auth = {"Authorization": f"Bearer {key}"}

    def _get(self, path: str, **params: str) -> Any:
        r = self._http.get(path, params=params, headers=self._auth)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def billers(self) -> dict[str, Biller]:
        found = {}
        for raw in self._get("/billers"):
            b = Biller(*(str(raw[k]) for k in ("id", "name", "account", "ifsc")))
            if not re.fullmatch("[0-9]{9,18}", b.account) or not re.fullmatch("[A-Z]{4}0[A-Z0-9]{6}", b.ifsc):
                raise BadRecord("a biller's account is not valid")
            found[b.id] = b
        return found

    def bill(self, bill_id: str) -> Bill | None:
        raw = self._get(f"/bills/{bill_id}")
        bill = Bill.read(raw) if raw else None
        if bill and bill.id != bill_id:
            raise BadRecord("the biller sent another bill")
        return bill

    def unpaid(self, customer: str) -> list[Bill]:
        """One bad record is left out, so it cannot hide the rest."""
        found = []
        for raw in self._get("/bills", customer=customer):
            try:
                found.append(Bill.read(raw))
            except BadRecord:
                continue
        return [b for b in found if not b.paid]


UNREACHABLE = (httpx.HTTPError, BadRecord)


def reach_or_refuse() -> Refused:
    return Refused(503, "The billers' records cannot be read. No decision was made and no money moved. Try again.")
