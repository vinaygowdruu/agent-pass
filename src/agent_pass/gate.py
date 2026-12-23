"""The only part the agent can reach. It holds no key, and its database login cannot write a pass or an approval."""

import logging
import os
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Annotated, Any

import psycopg
from fastapi import FastAPI, Path, Request
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from agent_pass import audit, signing
from agent_pass.asks import PATH, PaymentAsk, Reference, facts
from agent_pass.billers import UNREACHABLE, Bill, BillerLink, reach_or_refuse
from agent_pass.config import load_limits
from agent_pass.db import Conn, Refused, Row, Store, alert, lock_customer, open_pool
from agent_pass.rules import COUNTED, decide, rupees

log = logging.getLogger("agent_pass.gate")
MAX_BODY = 5_000
SAYS = {
    "READY": "Allowed. The payment is on its way.",
    "SENDING": "Allowed. The payment is on its way.",
    "PAID": "Paid.",
}


class Gate:
    def __init__(self, store: Store, billers: BillerLink) -> None:
        self.store, self.billers = store, billers

    def authenticate(self, method: str, path: str, headers: Mapping[str, str], body: bytes) -> str:
        """P01. The answer never says which part was wrong."""
        s, now = self.store, self.store.clock()
        agent_id, stamp, nonce, signature = (
            headers.get(k, "") for k in ("x-agent-id", "x-time", "x-nonce", "x-signature")
        )
        no = Refused(401, "The request is not signed correctly, is too old, or was already used.")
        if not (
            re.fullmatch("[0-9]{1,12}", stamp) and re.fullmatch("[A-Za-z0-9]{16,64}", nonce) and agent_id.isprintable()
        ):
            raise no
        if abs(now.timestamp() - int(stamp)) > s.limits.request_max_age_seconds:
            raise no
        with s.pool.connection() as c:
            agent = c.execute("select public_key from agents where id = %s", (agent_id,)).fetchone()
            if not agent or not signing.valid(bytes(agent["public_key"]), signature, method, path, stamp, nonce, body):
                raise no
            c.execute(
                "delete from used_requests where agent_id = %s and at < %s",
                (agent_id, now - 3 * timedelta(seconds=s.limits.request_max_age_seconds)),
            )
            if not c.execute(
                "insert into used_requests values (%s, %s, %s) on conflict do nothing returning 1",
                (agent_id, nonce, now),
            ).fetchone():
                raise no
            recent = c.execute(
                "select count(*) as n from used_requests where agent_id = %s and at > %s",
                (agent_id, now - timedelta(minutes=1)),
            ).fetchone()
        if recent and recent["n"] > s.limits.requests_per_minute:
            raise Refused(429, "Too many requests. Wait a minute.")
        return agent_id

    def _pass(self, c: Conn, pass_id: str, agent_id: str) -> Row | None:
        return c.execute("select * from passes where id = %s and agent_id = %s", (pass_id, agent_id)).fetchone()

    # ------------------------------------------------------------ what the agent can do
    def passes(self, agent_id: str) -> list[Row]:
        with self.store.pool.connection() as c:
            return c.execute(
                "select id, state, ends_at from passes where agent_id = %s and state <> 'revoked' order by created_at desc limit 20",
                (agent_id,),
            ).fetchall()

    def bills(self, agent_id: str, pass_id: str) -> list[dict[str, Any]]:
        with self.store.pool.connection() as c:
            p = self._pass(c, pass_id, agent_id)
            agent = c.execute("select suspended from agents where id = %s", (agent_id,)).fetchone()
            if not p or p["state"] != "active" or self.store.clock() >= p["ends_at"] or not agent or agent["suspended"]:
                raise Refused(403, "There is no active pass with this number for this agent.")
            names = {
                r["id"]: (r["name"], r["kind"])
                for r in c.execute(
                    "select b.id, b.name, b.kind from pass_payees join billers b on b.id = biller_id where pass_id = %s",
                    (pass_id,),
                )
            }
        try:
            found = self.billers.unpaid(p["customer_id"])
        except UNREACHABLE:
            raise reach_or_refuse() from None
        return [
            {
                "bill_id": b.id,
                "payee": names[b.biller][0],
                "for": names[b.biller][1],
                "amount_paise": b.amount_paise,
                "due": b.due,
                "note": b.note,
            }
            for b in found
            if b.biller in names and b.customer == p["customer_id"]
        ]

    def ask(self, agent_id: str, ask: PaymentAsk, headers: Mapping[str, str], body: bytes) -> Row:
        s = self.store
        old = self._same(agent_id, ask)
        if old:
            return old
        try:
            bill = self.billers.bill(ask.bill_id)
        except UNREACHABLE:
            raise reach_or_refuse() from None
        with s.pool.connection() as c:
            p = self._pass(c, ask.pass_id, agent_id)
            if p:
                lock_customer(c, p["customer_id"])
                p = self._pass(c, ask.pass_id, agent_id)  # it may have been revoked while this waited
            now = s.clock()
            d = decide(facts(c, now, s.limits, agent_id, p, ask.amount_paise, bill), s.limits)
            row = self._add(c, agent_id, ask, headers, body, p, bill, d.state, d.rule, d.reason)
            if row is None:  # the same reference arrived twice at the same moment
                return self._same(agent_id, ask, c) or {}
            audit.write(
                c, now, agent_id, f"asked: {d.state.lower()}",
                payment=row["id"], bill=ask.bill_id, amount_paise=ask.amount_paise, rule=d.rule,
            )  # fmt: skip
            if p and d.state == "REFUSED" and d.rule in COUNTED:
                self._maybe_pause(c, p)
            return row

    def _same(self, agent_id: str, ask: PaymentAsk, c: Conn | None = None) -> Row | None:
        if c is None:
            with self.store.pool.connection() as c2:
                return self._same(agent_id, ask, c2)
        old = c.execute(_FIND, (agent_id, ask.reference)).fetchone()
        if old and (old["pass_id"], old["bill_id"], old["amount_paise"]) != (
            ask.pass_id,
            ask.bill_id,
            ask.amount_paise,
        ):
            raise Refused(409, "This reference was already used for another request.")
        return old

    def _add(
        self, c: Conn, agent_id: str, ask: PaymentAsk, headers: Mapping[str, str], body: bytes,
        p: Row | None, bill: Bill | None, state: str, rule: str, reason: str,
    ) -> Row | None:  # fmt: skip
        now = self.store.clock()
        customer = p["customer_id"] if p else None
        biller = bill.biller if bill and bill.customer == customer else None
        return c.execute(
            """insert into payments (agent_id, reference, pass_id, customer_id, bill_id, biller_id, amount_paise, req_path, req_time,
                 req_nonce, req_signature, req_body, state, rule, reason, requested_at, ended_at)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (agent_id, reference) do nothing returning *, null as receipt""",
            (
                agent_id,
                ask.reference,
                ask.pass_id,
                customer,
                ask.bill_id,
                biller,
                ask.amount_paise,
                PATH,
                headers["x-time"],
                headers["x-nonce"],
                headers["x-signature"],
                body,
                state,
                rule,
                reason,
                now,
                now if state == "REFUSED" else None,
            ),  # fmt: skip
        ).fetchone()

    def _maybe_pause(self, c: Conn, p: Row) -> None:
        s, now = self.store, self.store.clock()
        since = max(now - timedelta(minutes=s.limits.pause_window_minutes), p["resumed_at"] or p["created_at"])
        bad = c.execute(
            "select count(*) as n from payments where pass_id = %s and agent_id = %s and state = 'REFUSED' and rule = any(%s) and requested_at >= %s",
            (p["id"], p["agent_id"], list(COUNTED), since),
        ).fetchone()
        if p["state"] == "active" and bad and bad["n"] >= s.limits.pause_after_refusals:
            why = f"Paused automatically after {bad['n']} refused requests."
            c.execute("update passes set state = 'paused', note = %s where id = %s", (why, p["id"]))
            alert(c, now, "warning", f"Pass {p['id']} of agent {p['agent_id']}: {why}")
            audit.write(c, now, "gate", "paused a pass", pass_id=p["id"], refusals=bad["n"])

    def find(self, agent_id: str, reference: str) -> Row:
        with self.store.pool.connection() as c:
            row = c.execute(_FIND, (agent_id, reference)).fetchone()
        if not row:
            raise Refused(404, "There is no payment with this reference.")
        return row


_FIND = "select p.*, r.sealed as receipt from payments p left join receipts r on r.payment_id = p.id where agent_id = %s and reference = %s"


def answer(p: Row) -> dict[str, Any]:
    return {
        "payment": p["id"],
        "reference": p["reference"],
        "bill_id": p["bill_id"],
        "amount": rupees(p["amount_paise"]),
        "state": p["state"],
        "reason": SAYS.get(p["state"], p["reason"]),
        "receipt": p["receipt"],
    }


def create_app(gate: Gate) -> FastAPI:
    app = FastAPI(title="Agent pass: gate", docs_url=None, redoc_url=None, openapi_url=None)
    errors(app, log)
    app.add_middleware(SmallBodies, most=MAX_BODY)

    async def signed(request: Request) -> tuple[str, dict[str, str], bytes]:
        body = await request.body()
        if request.url.query:
            raise Refused(422, "Nothing may follow a question mark in the address, because it is not signed.")
        headers = dict(request.headers)
        return (
            await run_in_threadpool(gate.authenticate, request.method, request.url.path, headers, body),
            headers,
            body,
        )

    @app.get("/v1/passes")
    async def passes(request: Request) -> list[dict[str, Any]]:
        agent, _, _ = await signed(request)
        return await run_in_threadpool(gate.passes, agent)

    @app.get("/v1/passes/{pass_id}/bills")
    async def bills(
        pass_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9-]{1,40}$")], request: Request
    ) -> list[dict[str, Any]]:
        agent, _, _ = await signed(request)
        return await run_in_threadpool(gate.bills, agent, pass_id)

    @app.post(PATH)
    async def ask(request: Request) -> dict[str, Any]:
        agent, headers, body = await signed(request)
        try:
            wanted = PaymentAsk.model_validate_json(body)
        except ValidationError as e:
            known = {str(x["loc"][0]) for x in e.errors() if x["loc"]} & set(PaymentAsk.model_fields)
            extra = any(x["type"] == "extra_forbidden" for x in e.errors())
            what = (
                "Only pass_id, bill_id, amount_paise and reference are accepted."
                if extra
                else f"Check: {', '.join(sorted(known)) or 'body'}."
            )
            raise Refused(422, what) from None  # never repeat the values
        return answer(await run_in_threadpool(gate.ask, agent, wanted, headers, body))

    @app.get(PATH + "/{reference}")
    async def find(reference: Reference, request: Request) -> dict[str, Any]:
        agent, _, _ = await signed(request)
        return answer(await run_in_threadpool(gate.find, agent, reference))

    @app.get("/health")
    def health() -> dict[str, bool]:
        with gate.store.pool.connection() as c:
            c.execute("select 1")
        return {"ok": True}

    return app


class SmallBodies:
    """Stops reading once a request is larger than any honest one."""

    def __init__(self, app: Any, most: int) -> None:
        self.app, self.most = app, most

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body, more = b"", True
        while more:
            part = await receive()
            if part["type"] == "http.disconnect":
                return
            body, more = body + part.get("body", b""), part.get("more_body", False)
            if len(body) > self.most:
                await JSONResponse({"error": "The request is too large."}, 413)(scope, receive, send)
                return
        given = False

        async def whole() -> Any:
            nonlocal given
            if given:
                return await receive()
            given = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, whole, send)


def errors(app: FastAPI, log: logging.Logger) -> None:
    """The same plain answers for the gate and the console."""

    @app.exception_handler(Refused)
    async def refused(_: Request, e: Refused) -> JSONResponse:
        return JSONResponse({"error": e.message}, e.code)

    async def broken(_: Request, e: Exception) -> JSONResponse:
        log.error("database problem: %s", type(e).__name__)
        return JSONResponse({"error": "No decision was made and no money moved. Try again."}, 503)

    app.add_exception_handler(psycopg.Error, broken)
    app.add_exception_handler(PoolTimeout, broken)


def production_app() -> FastAPI:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    store = Store(open_pool(os.environ["DATABASE_URL"]), load_limits())
    return create_app(Gate(store, BillerLink(os.environ["OUTSIDE_URL"], os.environ["BILLER_KEY"])))
