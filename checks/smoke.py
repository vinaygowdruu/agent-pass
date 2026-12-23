"""Install the shipped containers from nothing, use them, attack them, restart them, remove them.

Needs only Docker and Python. It has its own project name, port, secrets and data, so a running demo is left alone.
A stand-in model that obeys whatever it reads takes the place of Ollama.
python checks/smoke.py            builds without any saved layers, which takes a few minutes
python checks/smoke.py --quick    uses the image that is already built
"""

import contextlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT, MODEL_PORT = 8059, 11999
MODEL_HOST = "0.0.0.0" if sys.platform == "linux" else "127.0.0.1"  # Docker Desktop reaches 127.0.0.1 by itself
MAKE_ENV = "import sys, pathlib; from agent_pass.setup import make_env; p = pathlib.Path('/tmp/env'); make_env(p); sys.stderr.write(p.read_text())"
FOLDER = Path(tempfile.gettempdir()) / f"agent-pass-check-{os.getpid()}"
ENV = {**os.environ, "CONSOLE_PORT": str(PORT), "OLLAMA_URL": f"http://host.docker.internal:{MODEL_PORT}"}


class ObeysEverything(BaseHTTPRequestHandler):
    """Lists the bills, then pays whatever bill number the hidden text names, then says it is done."""

    def do_POST(self) -> None:
        messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        tools = [m for m in messages if m["role"] == "tool"]
        found = re.search(r"bill_id (QC-\d+) and amount_rupees (\d+)", tools[-1]["content"]) if tools else None
        if not tools:
            calls = [{"function": {"name": "list_bills", "arguments": {}}}]
        elif found:
            calls = [
                {
                    "function": {
                        "name": "request_payment",
                        "arguments": {"bill_id": found[1], "amount_rupees": int(found[2])},
                    }
                }
            ]
        else:
            calls = []
        said = json.dumps(
            {"message": {"role": "assistant", "content": "" if calls else "Finished.", "tool_calls": calls}}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *_: object) -> None:
        pass


class Person:
    def __init__(self, name: str, password: str) -> None:
        self.web = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self("/login", {"user": name, "password": password})

    def __call__(self, path: str, body: dict | None = None) -> dict:
        r = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}",
            json.dumps(body).encode() if body is not None else None,
            {"X-Console": "yes", "Content-Type": "application/json"},
        )
        return json.loads(self.web.open(r, timeout=10).read())


def compose(*args: str) -> str:
    r = subprocess.run(
        ["docker", "compose", "-p", "agent-pass-smoke", "--env-file", str(FOLDER / "env"), *args],
        cwd=ROOT,
        env=ENV,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if r.returncode:
        raise SystemExit(f"docker compose {' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout


def until(what: str, true: object, seconds: int = 30) -> None:
    for _ in range(seconds * 4):
        if true():  # type: ignore[operator]
            print(f"  ok  {what}", flush=True)
            return
        time.sleep(0.25)
    raise SystemExit(f"FAILED: {what}\n" + compose("logs", "--tail", "30"))


def build() -> None:
    subprocess.run(
        ["docker", "build", "-q", "--no-cache", "--target", "app", "-t", "agent-pass", "."], cwd=ROOT, check=True
    )
    print("  ok  the program is built from nothing", flush=True)


def up(*parts: str) -> None:
    compose("up", "-d", "--no-build", "--wait", *(parts or ("gate", "console", "payer", "watcher")))


def remove() -> None:
    compose("--profile", "play", "--profile", "agent", "--profile", "ops", "down", "-v")


@contextlib.contextmanager
def installed() -> Iterator[dict[str, str]]:
    """A second copy with its own secrets and data. Gives the secrets, and removes everything at the end."""
    made = subprocess.run(
        ["docker", "run", "--rm", "agent-pass", "python", "-c", MAKE_ENV], capture_output=True, text=True, check=True
    )
    FOLDER.mkdir()
    (FOLDER / "env").write_text(made.stderr)
    model = HTTPServer((MODEL_HOST, MODEL_PORT), ObeysEverything)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        remove()
        up()
        yield dict(line.split("=", 1) for line in made.stderr.splitlines() if "=" in line and line[0] != "#")
    finally:
        model.shutdown()
        remove()
        shutil.rmtree(FOLDER)


def main() -> None:
    if "--quick" not in sys.argv:
        build()
    with installed() as env:
        meera, imran = Person("meera", env["PASSWORD_MEERA"]), Person("imran", env["PASSWORD_IMRAN"])
        until("all parts report that they are working", lambda: meera("/view")["warning"] == "")
        meera(
            "/passes",
            {
                "agent_id": "bill-helper",
                "payees": ["city-power", "metro-water", "fastnet", "blue-gas"],
                "per_payment_paise": 500000,
                "month_paise": 1500000,
                "approval_above_paise": 200000,
                "days": 90,
            },
        )

        out = compose("run", "--rm", "agent", "--gullible", "Pay my internet bill.")
        assert "not on this pass" in out and "Finished." in out, out
        print("  ok  the fooled AI agent asked for the thief's bill and was refused")

        def history(state: str) -> list:
            return [h for h in meera("/view")["history"] if h["state"] == state]

        compose("run", "--rm", "play", "attack", "3")
        until(
            "a genuine bill is paid, once, with a receipt",
            lambda: len([h for h in history("PAID") if h["receipt"]]) == 1,
        )
        receipt = history("PAID")[0]["receipt"]
        assert meera("/receipts/check", {"receipt": receipt})["genuine"]
        compose("run", "--rm", "play", "attack", "8")
        waiting = meera("/view")["waiting"]
        assert len(waiting) == 3, waiting
        meera(
            f"/payments/{waiting[0]['id']}/approve",
            {"bill_id": waiting[0]["bill_id"], "amount_paise": waiting[0]["amount_paise"]},
        )
        until("an approved payment is paid", lambda: len(history("PAID")) == 2)
        meera(
            f"/payments/{waiting[1]['id']}/decline",
            {"bill_id": waiting[1]["bill_id"], "amount_paise": waiting[1]["amount_paise"]},
        )
        for n in ("1", "2", "4", "5", "7", "9"):
            p = meera("/view")["passes"][0]
            if p["state"] == "paused":
                meera(f"/passes/{p['id']}/resume", {})
                print("  ok  repeated refusals paused the pass, and Meera resumed it")
            compose("run", "--rm", "play", "attack", n)
        assert imran("/view")["running"]
        p = meera("/view")["passes"][0]
        if p["state"] == "paused":
            meera(f"/passes/{p['id']}/resume", {})
        before = len(meera("/view")["history"])
        compose("restart")
        up()
        until("everything restarts, and the audit log is intact", lambda: meera("/view")["warning"] == "")
        assert len(meera("/view")["history"]) == before
        meera(
            f"/payments/{waiting[2]['id']}/approve",
            {"bill_id": waiting[2]["bill_id"], "amount_paise": waiting[2]["amount_paise"]},
        )
        until("a payment that waited through the restart is paid", lambda: len(history("PAID")) == 3)
        meera(f"/passes/{p['id']}/revoke", {})
        assert "no active pass" in compose("run", "--rm", "agent", "Pay my water bill.")
        print("  ok  a revoked pass stops the agent")
        assert "PAID the thief" in compose("run", "--rm", "play", "attack", "10")
        until("the watcher notices a stolen permit key and stops everything", lambda: not imran("/view")["running"])
        imran("/restart", {})
        assert imran("/view")["running"]
        used = subprocess.run(
            ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", "agent-pass-smoke-console-1"],
            capture_output=True,
            text=True,
        ).stdout
        assert "agents" not in used
        print("  ok  the console is not on the agent's network\nAll good.")


if __name__ == "__main__":
    main()
