"""First start: make the tables, the four limited roles, the keys, two agents and the logins."""

import base64
import os
import secrets
import sys
from pathlib import Path

import psycopg

from agent_pass import db, people
from agent_pass.signing import new_key

PEOPLE = {"meera": ("Meera", "customer"), "arjun": ("Arjun", "customer"), "imran": ("Imran", "analyst")}
AGENTS = {"bill-helper": "Bill helper", "quick-assistant": "Quick assistant"}
BILLERS = {
    "city-power": "City Power",
    "metro-water": "Metro Water",
    "fastnet": "FastNet Broadband",
    "blue-gas": "Blue Gas",
    "quickcash": "QuickCash Services",
}

KINDS = {"city-power": "electricity", "metro-water": "water", "fastnet": "internet", "blue-gas": "gas"}


def env_name(agent_id: str) -> str:
    return agent_id.upper().replace("-", "_")


def make_env(path: Path) -> None:
    """Write fresh random secrets for this computer. Never overwrites."""
    if path.exists():
        print(f"{path.name} already exists, so nothing was changed.")
        return
    values = {"DB_ADMIN_PASSWORD": secrets.token_hex(16)}
    values |= {f"DB_{r.upper()}_PASSWORD": secrets.token_hex(16) for r in db.ROLES}
    values |= {k: secrets.token_urlsafe(32) for k in ("BANK_READ_KEY", "BILLER_KEY")}
    for name in ("PERMIT", "RECEIPT", *map(env_name, AGENTS)):
        values[f"{name}_PRIVATE_KEY"], values[f"{name}_PUBLIC_KEY"] = new_key()
    for name in PEOPLE:
        values[f"PASSWORD_{name.upper()}"] = secrets.token_urlsafe(9)
    path.write_text(
        "# Made for this computer only. Do not share or commit this file.\n"
        + "".join(f"{k}={v}\n" for k, v in values.items()),
        encoding="utf-8",
    )
    print(f"{path.name} was made.")


def prepare() -> None:
    admin = os.environ["DATABASE_ADMIN_URL"]
    db.create(admin, {r: os.environ[f"DB_{r.upper()}_PASSWORD"] for r in db.ROLES})
    with psycopg.connect(admin) as c:
        for agent_id, name in AGENTS.items():
            public = base64.b64decode(os.environ[f"{env_name(agent_id)}_PUBLIC_KEY"])
            c.execute("insert into agents values (%s, %s, %s) on conflict (id) do nothing", (agent_id, name, public))
        for biller_id, name in BILLERS.items():
            c.execute(
                "insert into billers (id, name, kind) values (%s, %s, %s) on conflict (id) do update set kind = excluded.kind",
                (biller_id, name, KINDS.get(biller_id, "")),
            )
        for user_id, (name, role) in PEOPLE.items():
            people.add(c, user_id, name, role, os.environ[f"PASSWORD_{user_id.upper()}"])
    print("The database is ready.")


if __name__ == "__main__":  # pragma: no cover
    if len(sys.argv) == 3 and sys.argv[1] == "make-env":
        make_env(Path(sys.argv[2]))
    else:
        prepare()
