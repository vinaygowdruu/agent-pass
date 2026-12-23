"""Web API and page for the customer and the analyst. It runs apart from the gate."""

import logging
import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import Cookie, Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_pass import people
from agent_pass.asks import Id, Paise
from agent_pass.config import load_limits
from agent_pass.console import Console
from agent_pass.db import Refused, Row, Store, open_pool
from agent_pass.gate import SmallBodies, errors
from agent_pass.signing import unseal

log = logging.getLogger("agent_pass.console")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Strict):
    user: Annotated[str, Field(pattern=r"^[A-Za-z0-9._ -]{1,40}$")]
    password: Annotated[str, Field(min_length=1, max_length=200)]


class NewPass(Strict):
    agent_id: Id
    payees: Annotated[list[Id], Field(max_length=50)]
    per_payment_paise: Paise
    month_paise: Paise
    approval_above_paise: Annotated[int, Field(ge=0, le=10**13, strict=True)]
    days: Annotated[int, Field(strict=True)]


class Shown(Strict):
    bill_id: Id
    amount_paise: Paise


class Receipt(Strict):
    receipt: Annotated[str, Field(min_length=1, max_length=5000)]


def create_app(console: Console, receipt_public: str, secure_cookie: bool = False) -> FastAPI:
    app = FastAPI(title="Agent pass: console", docs_url=None, redoc_url=None, openapi_url=None)
    errors(app, log)
    app.add_middleware(SmallBodies, most=20_000)
    store = console.store

    @app.exception_handler(RequestValidationError)
    async def unreadable(_: Request, e: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": "Some fields are missing or not valid."}, 422)  # never repeat the values

    def person(pass_session: Annotated[str, Cookie()] = "", x_console: Annotated[str, Header()] = "") -> Row:
        if x_console != "yes":  # another website cannot add this header
            raise Refused(403, "Use the console.")
        return people.who(store, pass_session)

    Person = Annotated[Row, Depends(person)]

    @app.post("/login")
    def login(b: Login, response: Response, x_console: Annotated[str, Header()] = "") -> dict[str, bool]:
        if x_console != "yes":
            raise Refused(403, "Use the console.")
        token = people.login(store, b.user.strip().lower(), b.password)
        response.set_cookie(
            "pass_session",
            token,
            max_age=store.limits.session_minutes * 60,
            httponly=True,
            samesite="strict",
            secure=secure_cookie,
        )
        return {"ok": True}

    @app.post("/logout")
    def logout(_: Person, response: Response, pass_session: Annotated[str, Cookie()] = "") -> dict[str, bool]:
        people.logout(store, pass_session)
        response.delete_cookie("pass_session")
        return {"ok": True}

    @app.get("/view")
    def view(user: Person) -> dict[str, Any]:
        return console.view(user)

    @app.post("/passes", status_code=201)
    def create(b: NewPass, user: Person) -> dict[str, str]:
        return {
            "pass_id": console.create_pass(
                user, b.agent_id, b.payees, b.per_payment_paise, b.month_paise, b.approval_above_paise, b.days
            )
        }

    @app.post("/passes/{pass_id}/pause")
    def pause(pass_id: Id, user: Person) -> dict[str, int]:
        return {"already_left": console.pause(user, pass_id)}

    @app.post("/passes/{pass_id}/resume")
    def resume(pass_id: Id, user: Person) -> dict[str, bool]:
        console.resume(user, pass_id)
        return {"ok": True}

    @app.post("/passes/{pass_id}/revoke")
    def revoke(pass_id: Id, user: Person) -> dict[str, int]:
        return {"already_left": console.revoke(user, pass_id)}

    @app.post("/payments/{payment_id}/approve")
    def approve(payment_id: int, b: Shown, user: Person) -> dict[str, bool]:
        console.answer(user, payment_id, True, b.bill_id, b.amount_paise)
        return {"ok": True}

    @app.post("/payments/{payment_id}/decline")
    def decline(payment_id: int, b: Shown, user: Person) -> dict[str, bool]:
        console.answer(user, payment_id, False, b.bill_id, b.amount_paise)
        return {"ok": True}

    @app.post("/agents/{agent_id}/suspend")
    def suspend(agent_id: Id, user: Person) -> dict[str, bool]:
        console.suspend(user, agent_id)
        return {"ok": True}

    @app.post("/agents/{agent_id}/restore")
    def restore(agent_id: Id, user: Person) -> dict[str, bool]:
        console.restore(user, agent_id)
        return {"ok": True}

    @app.post("/stop")
    def stop(user: Person) -> dict[str, bool]:
        console.stop(user)
        return {"ok": True}

    @app.post("/restart")
    def restart(user: Person) -> dict[str, bool]:
        console.restart(user)
        return {"ok": True}

    @app.post("/receipts/check")
    def check(b: Receipt, _: Person) -> dict[str, Any]:
        content = unseal(receipt_public, "receipt", b.receipt)
        return {"genuine": content is not None, "content": content}

    @app.get("/receipt-key")
    def key() -> dict[str, str]:
        """Public on purpose: with it, anyone can check a receipt without this program."""
        return {"ed25519_public_key": receipt_public}

    @app.get("/")
    def page() -> FileResponse:
        policy = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src data:; frame-ancestors 'none'"
        return FileResponse(
            Path(__file__).with_name("console.html"),
            headers={"Cache-Control": "no-store", "Content-Security-Policy": policy},
        )

    @app.get("/health")
    def health() -> dict[str, bool]:
        with store.pool.connection() as c:
            c.execute("select 1")
        return {"ok": True}

    return app


def production_app() -> FastAPI:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    store = Store(open_pool(os.environ["DATABASE_URL"]), load_limits())
    return create_app(Console(store), os.environ["RECEIPT_PUBLIC_KEY"], os.environ.get("SECURE_COOKIE") == "yes")
