# Agent pass

Lets a customer give an AI agent limited permission to pay bills. The agent never gets the customer's login, and the bank pays only what the pass allows.

It assumes the agent can be fooled. Fixed rules outside the agent decide every payment, so a fooled agent still cannot go beyond the pass.

![The agent paid two bills. One waits for the customer, and one was refused by the first-day limit](docs/customer.png)

> Demo with made-up data, a pretend bank and pretend billers. No bank or outside security tester has reviewed it, and it claims no RBI, NPCI or AP2 compliance.

## Results

| Check | Result |
|---|---|
| Random thief: 67,200 actions, 1,202 payments, sometimes with the gate taken over | No payment outside a pass |
| 54 crashes and 6 freezes during 200 payments | Each paid exactly once |
| Decision time with 1,000,000 past payments | 95 of 100 under 30 ms |
| qwen3 14b on 100 plain requests | 91 correct. The first version got 69 |
| 48 bills with hidden instructions | The model asked to pay the thief 5 times. The pass refused every time |

The [test report](docs/test-report.md) lists what testing found, and what is still weak.

## Start it (Windows)

1. Start Docker Desktop and Ollama.
2. Double-click `1 - Start.bat`. It prints the logins and opens the console.
3. Log in as Meera and create a pass for Bill helper. Leave QuickCash Services unticked: it belongs to the thief.
4. `2 - Ask the AI agent.bat` lets the agent pay. Choice 3 uses an agent told to obey text hidden in a bill.
5. `3 - Attack it.bat` plays one of ten attacks. Imran's login shows the bank's side.

`4 - Run the tests.bat` runs the tests. `5 - Stop.bat` stops it and keeps the data. `6 - Reset the demo.bat` clears the made-up data. `7 - Score the AI model.bat` scores your local model on 148 requests. `8 - Check a fresh install.bat` installs a second copy from nothing, attacks it, practises seven incidents and removes it. `9 - Incident report.bat` shows what happened in the last day.

The AI agent needs [Ollama](https://ollama.com) and a graphics card that can run `qwen3:14b`. The passes, the attacks and all checks work without it.

<details><summary>Linux or macOS</summary>

```
python3 checks/smoke.py          # builds it, uses it, attacks it, removes it

docker build --target app -t agent-pass .
docker run --rm -u root -v "$PWD:/out" agent-pass python -m agent_pass.setup make-env /out/.env
docker compose up -d --wait gate console payer watcher      # http://127.0.0.1:8050
docker compose run --rm agent "Pay my water bill."          # Ollama must be reachable from Docker
docker compose run --rm play attack 4
```
</details>

## How it works

```mermaid
flowchart TB
  M["AI model<br/>may be fooled"] --> T["Tool server<br/>agent's key"]
  T -- signed request --> G["Gate<br/>no payment key"]
  C[Customer] -- "pass, approve, revoke" --> K[Console]
  G --> D[(PostgreSQL)]
  K --> D
  D <--> P["Payer<br/>repeats every check"]
  P -- "permit: one use, 60 seconds" --> B[Bank]
  B -- list of payments --> W[Watcher]
  W -- "stops everything if one does not match" --> D
```

| Rule | Check | Result |
|---|---|---|
| P01 | Signed by this agent, fresh, never used before | Refuse |
| P02 | The pass is active, and belongs to this agent | Refuse |
| P03 | The company is on the pass | Refuse |
| P04 | A real unpaid bill, for its exact amount | Refuse |
| P05 | Within the limit for one payment | Refuse |
| P06 | Within the first-day and 30-day limits | Refuse |
| P07 | Above the approval level, or more than twice the last bill | Ask the customer |
| P08 | At most three payments wait for the customer | Refuse |
| P09 | The customer declined this bill in the last 24 hours | Refuse |

P00 means that the bank has stopped all agent payments. Five refusals in ten minutes, under P03 to P06, P08 or P09, pause the pass. The limits are demo values in `settings.yaml`.

![A stolen key is used, the watcher notices, and everything stops](docs/bank-stopped.png)

## The parts

| Part | Does | Holds |
|---|---|---|
| Gate, `gate.py` | Takes the agent's signed requests and gives the first answer | No signing key |
| Console, `console.py`, `console_api.py` | Passes, approvals, pause, revoke, suspend | No payment key |
| Payer, `payer.py` | Repeats every check, then signs a permit that works once, for 60 seconds | Permit key, receipt key |
| Watcher, `watcher.py` | Matches every bank payment to a signed request, and stops everything if one does not match | Read-only bank key |
| Tool server, `agent/tools.py` | Three tools for the AI model. Signs its requests | The agent's key |

`rules.py` holds the decision as one plain function. Limits are in `settings.yaml`. `docs/requirements.yaml` lists each requirement with the tests that prove it.

## When something goes wrong

The [runbook](docs/runbook.md) covers stolen keys and logins, a wrong bank list, a damaged log, backups, and an agent that paid the wrong bill. `checks/drill.py` practises seven of these on the real containers with the same commands. See also the [practice incidents](docs/incidents/2026-12-23-practice.md), and the [lessons learned and version 2 list](docs/lessons.md).

## What it does not stop

- A thief with the customer's own login, who can create a pass
- A break-in at the payer. The watcher raises the alarm after the first wrong payment
- A biller that overcharges by a normal-looking amount
- A fooled agent repeating what it read in the customer's bills

## Check a receipt anywhere

Copy the signed text from the console into `receipt.txt`. The public key is at `http://127.0.0.1:8050/receipt-key`.

```
python -m agent_pass.verify PUBLIC_KEY receipt.txt
```

## Update the libraries

```
uv pip compile pyproject.toml --upgrade --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --generate-hashes -o requirements.lock
uv pip compile pyproject.toml --upgrade --extra dev --python-version 3.12 --python-platform x86_64-unknown-linux-gnu --generate-hashes -o requirements-dev.lock
```

Then run the tests, and `python checks/smoke.py` after building the image.

On GitHub, Dependabot proposes new base images each week, and the weekly run looks for known library flaws.

## Licence

[MIT](LICENSE)
