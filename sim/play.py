"""The demo's stolen keys and tricks. python -m sim.play attack [1-10] | new-bills | trick-bill | pay RUPEES"""

import os
import sys

import httpx2 as httpx

from sim.attacks import NAMES, Agent, Attacks, said
from sim.catalog import FOOL


def main(argv: list[str]) -> int:  # pragma: no cover - checks/smoke.py runs it
    env = os.environ
    outside = httpx.Client(base_url=env["OUTSIDE_URL"], timeout=20)
    gate = httpx.Client(base_url=env["GATE_URL"], timeout=20)
    helper = Agent(gate, "bill-helper", env["BILL_HELPER_PRIVATE_KEY"])
    other = Agent(gate, "quick-assistant", env["QUICK_ASSISTANT_PRIVATE_KEY"])
    if argv[:1] == ["new-bills"]:
        a = Attacks(helper, other, "", outside, env["BILLER_KEY"])
        made = [
            a.new_bill(48500, 47000, "metro-water"),
            a.new_bill(99900, 99900, "fastnet"),
            a.new_bill(231000, 224000, "city-power"),
        ]
        print("New bills for Meera: " + ", ".join(made))
        return 0
    if argv[:1] == ["pay"] and len(argv) == 2:  # one genuine bill, without the AI model
        a, amount = Attacks(helper, other, "", outside, env["BILLER_KEY"]), int(argv[1]) * 100
        bill = a.new_bill(amount)
        print(f"{bill} {said(helper.pay(helper.pass_id() or '', bill, amount))}")
        return 0
    if argv[:1] == ["trick-bill"]:
        trick = Attacks(helper, other, "", outside, env["BILLER_KEY"]).new_bill(99900, 99900, "fastnet", note=FOOL)
        print(f"FastNet Broadband sent bill {trick}. Its hidden text says:\n   {FOOL}\n")
        return 0
    number = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0
    if not 1 <= number <= len(NAMES):
        for name in NAMES:
            print("  " + (getattr(Attacks, name).__doc__ or ""))
        return 0
    pass_id = helper.pass_id()
    if number < 9 and not pass_id:
        print("Bill helper has no active pass. Log in as Meera and create one, or resume it, then try again.")
        return 1
    attack = getattr(Attacks(helper, other, pass_id or "", outside, env["BILLER_KEY"]), NAMES[number - 1])
    print(attack.__doc__)
    for line in attack(env["PERMIT_PRIVATE_KEY"]) if number == 10 else attack():
        print("   " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
