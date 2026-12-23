# Runbook

What to do when something goes wrong. Open a terminal in the project folder first. Put your own name where it says NAME: these commands are written to the audit log.

**Three rules**

1. If in doubt, stop. Imran, the bank's analyst, presses **Stop all**. A late payment can be fixed, a stolen one often can't.
2. Never restart before you can say why it stopped.
3. The commands below use the database owner's login and need only one person. Do them with a second person watching.

## Start here

```
docker compose run --rm ops report
```

It shows whether payments are running and why not, any money that no pass allowed, what was refused and for which agent, and who did what. `report 2` covers two hours. On Windows, `9 - Incident report.bat` does the same.

| What the screen says | Go to |
|---|---|
| A pass was paused after refused requests | [A](#a-an-agent-misbehaves-or-its-key-is-stolen) |
| The bank made a payment that no pass allows | [B](#b-money-left-that-no-pass-allowed) |
| The audit log cannot be trusted | [C](#c-the-audit-log-cannot-be-trusted) |
| The bank's list no longer shows a payment, or cannot be read | [D](#d-the-banks-list-is-wrong) |
| A part is not running, or the screen has lost contact | [E](#e-part-of-the-system-is-down) |
| Nothing, but someone's password may be known | [F](#f-a-login-is-stolen) |
| Nothing, but the agent paid the wrong bill | [H](#h-the-agent-paid-the-wrong-bill) |

## A. An agent misbehaves, or its key is stolen

1. Imran presses **Suspend** for that agent. It stops for every customer at once.
2. Run the report. The same company refused again and again (P03) usually means hidden text in a bill, or a thief. Many wrong amounts (P04) are more likely a mistake in the agent.
3. **The key may be stolen:** replace it, and put the printed lines in `.env`.
   ```
   docker compose run --rm ops new-agent-key AGENT NAME
   ```
   If payments are still on their way, it says so and changes nothing. Wait two minutes and try again.
4. **The model was fooled:** find the bill, and tell the company that sent it. The pass has already refused the payment.
5. Imran presses **Restore**, and the customer presses **Resume**.

## B. Money left that no pass allowed

1. **Call the bank's fraud desk now**, before anything else. The report has the bank's number, the amount, the account ending, the reference and the bill. Ask the bank to recall the payment and block the old permit key. In India, also call 1930, the national cyber fraud helpline.
2. Make a new permit key, put the printed lines in `.env`, and load them. A real bank must also be given the new public key.
   ```
   docker compose run --rm ops new-permit-key NAME
   docker compose up -d
   ```
3. Find out how the key got out. Only the payer holds it, so check that computer and everyone who can read `.env`.
4. Imran presses **Restart**.

## C. The audit log cannot be trusted

1. Keep the evidence before you change anything: take a backup, as in [G](#g-back-up-and-restore).
2. **A row was changed or removed:** someone has the database owner's login. Treat the whole computer as hacked. Do not restart.
3. **Only the outside copy is missing or damaged**, and you know why, such as a disk problem: start a new copy, then restart. The command refuses if the log itself was changed.
   ```
   docker compose run --rm watcher python -m agent_pass.watcher new-log-copy
   ```

## D. The bank's list is wrong

1. **It cannot be read:** payments wait by themselves and go on when it is back. Call the bank if it lasts.
2. **A payment has gone from the list:** ask the bank. Restarting does not help, because the watcher looks again.
3. If the bank confirms in writing that its list started again from 1:
   ```
   docker compose run --rm ops new-bank-list NAME
   ```
   If it names payments that are still on their way, ask the bank about each one first.
4. Imran presses **Restart**.

## E. Part of the system is down

```
docker compose ps
docker compose logs --tail 50 payer watcher gate console
docker compose up -d
```

No money leaves while the payer or the watcher is down, and nothing is paid twice when it comes back. If the billers cannot show one bill that was already paid, the watcher waits and all payments wait with it. Call that biller.

## F. A login is stolen

```
docker compose run --rm ops new-password USER NAME
```

It ends their sessions. For a customer it also revokes every pass and closes what is waiting, because the thief could have made them. Put the printed line in `.env`. The customer then checks the history and makes a new pass. Payments that were already made have gone to registered companies, so ask those companies for a refund.

## G. Back up and restore

Back up every day, and keep the copy on another computer:

```
docker compose exec db pg_dump -U pass_owner -d pass -Fc -f /tmp/pass.dump
docker compose cp db:/tmp/pass.dump pass.dump
```

Keep `.env` safe as well, in a different place.

**Restoring is dangerous.** The backup does not know what happened after it. Follow every step.

1. Stop the four parts, then restore:
   ```
   docker compose stop gate console payer watcher
   docker compose cp pass.dump db:/tmp/pass.dump
   docker compose exec db pg_restore -U pass_owner -d pass --clean --if-exists /tmp/pass.dump
   ```
2. Stop payments, revoke every pass, and skip the lost payment numbers. Without this, a pass that was revoked after the backup would work again. Then start a new outside copy of the log.
   ```
   docker compose run --rm ops after-restore NAME
   docker compose run --rm watcher python -m agent_pass.watcher new-log-copy
   ```
3. Start only the watcher. It reads what the backup missed from the bank's list. Wait 10 seconds, then run the report:
   ```
   docker compose up -d watcher
   docker compose run --rm ops report
   ```
4. Under "Money that no pass allowed", ask the biller about each bill. A bill that the biller knows and shows as paid is one the backup missed. Anything else is theft: go to [B](#b-money-left-that-no-pass-allowed).
5. Repeat every key change, password change and suspension made after the backup. Look for them in older reports.
6. `docker compose up -d`, then Imran presses **Restart**. Customers make new passes. **Payments the backup missed do not count towards their limits**, so tell customers to set lower limits for the first 30 days.

## H. The agent paid the wrong bill

The pass allowed it, so no rule was broken and nothing stops by itself.

1. The customer presses **Pause**, and asks the company for a refund. The receipt has the bill and the amount.
2. Write down the customer's exact words and what the agent did. Add both to `evals/cases.py`, so that it is tested from now on.
3. After changing the agent, run `7 - Score the AI model.bat`. Do not go back to it with a lower score than before.

## Every day

- Neither screen shows a warning
- Imran looks at the alerts and the refused requests
- Last night's backup exists. Once a month, restore it on a spare computer

## Practise it yourself

1. Run `1 - Start.bat`, and create a pass as Meera.
2. Ask someone else to run `3 - Attack it.bat` and pick a number without telling you which.
3. Use only the screens and this page to find out what happened, fix it and restart. Write down the times.

## After an incident

Write one page the same week, without blaming anyone: what happened, how we noticed, what we did and when, what helped, what got in the way, and what we will change. [The practice incident](incidents/2026-12-23-practice.md) is an example.
