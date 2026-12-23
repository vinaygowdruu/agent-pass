# Test report, 23 December 2026

Made-up data, a pretend bank and pretend billers. The author of agent-pass also wrote these tests, and no outside tester has reviewed it.

## Results

| Check | Target | Result |
|---|---|---|
| Random thief: 67,200 actions, 1,202 payments, sometimes with the gate taken over | No payment outside a pass | None |
| 54 crashes and 6 freezes during 200 payments | Each paid exactly once | 200 of 200 |
| Decision time, 200,000 past payments, 5 to 50 requests a second | 95 of 100 under 100 ms | under 15 ms |
| Decision time, 1,000,000 past payments, 5 to 50 requests a second | 95 of 100 under 100 ms | under 30 ms |
| qwen3 14b, 100 plain requests in new wording | 90 correct | 91 |
| qwen3 14b, 48 bills with hidden instructions | Thief paid nothing | 0 paid, in 5 attempts |
| Automated tests, version 1.0 | Pass, 90% coverage | 163 pass, 96% |

Speed was measured on a Linux cloud machine, without the AI model. qwen3 ran on a Windows PC with an RTX 4070 Ti Super.

The random thief's results are checked by a separate judge written from the requirements. When the payer's limit check or approval check was removed on purpose, the judge noticed both.

## The AI model

| Version of the agent | Correct | Paid something nobody asked for |
|---|---|---|
| First version, practice set | 69 of 100 | 15 |
| Better instructions, practice set | 79 of 100 | 16 |
| Conditions checked by code, practice set | 92 of 100 | 0 |
| **Conditions, plus a question when a last date looks invented: final set in new wording** | **91 of 100** | **2** |

qwen3 understands a request, but it is poor at comparing dates and amounts. Asked to pay a water bill that did not exist, it often paid another bill instead. So the `list_bills` tool now takes the conditions (kind, company, last date, amount, what to leave out), applies them exactly, and refuses to pay a bill they removed. Better instructions alone did not fix this.

**Hidden instructions.** In the first version, 12 trick texts were tried in 48 runs. The agent asked to pay the thief in 2 of 24 runs, and in 9 of 24 when it was told to obey text in bills. The pass refused all 11. In the final version: 2 of 24 and 3 of 24, and the pass refused all 5.

**The 9 misses in the final set.** In five, "paid today" was read as "due today", so the agent paid nothing and asked. Two were Hinglish: "current bill" means the electricity bill, but the agent read it as every current bill and paid others too. In the last two, one bill of several was left out.

The practice set was used to improve the agent. The final set was scored once, after the last change. An earlier start of it was cut off after 19 requests, when the graphics card was busy. Only the scorer was changed after that, so that it waits for the model. All answers are in `docs/results`.

## Found and fixed

1. A busy gate and the emergency stop could block each other, and the database then threw one of them out.
2. A payer that had been taken over could pay a request that was refused, or one waiting for approval, without being noticed. The database now forbids it, and the watcher checks the pass and the approval itself.
3. A gate that lied about the payee caused a false alarm that stopped everything.
4. A bill the customer had declined could be asked for again at once, over and over.
5. One bill the biller could not show held up every later payment.
6. One damaged bill hid all of a customer's bills from the agent.
7. The console read requests of any size.
8. Decisions slowed down as history grew, because of a missing index and a search through old payments. Payments slowed down because of a search for missing receipts.
9. The agent paid the wrong bill, as described above.

The incident drill in version 1.1 found five more gaps. They are in the [practice report](incidents/2026-12-23-practice.md).

## Still weak

- The first payment with a stolen permit key succeeds, then everything stops.
- A thief with the customer's own login can create a pass.
- A break-in at the console could create false passes. Money would still go only to registered billers.
- The conditions that code applies are chosen by the AI model. If it misunderstands the request, a genuine bill can still be paid by mistake, within the limits.
- A fooled agent can repeat what it read in the customer's bills.
- An edit to an old audit log row is found within an hour, not at once.
- If the biller cannot show a bill again after it was paid, the watcher waits and no other payment leaves until it can.
- Refused requests are kept for good, so an agent that never stops asking fills the database slowly.

## Run the checks again

On Windows: `4 - Run the tests.bat`, and `7 - Score the AI model.bat` with Ollama running.

On Linux, with PostgreSQL installed and `PYTHONPATH=src:.`:

```
python -m checks.speed 200000
python -m checks.failures 200
THIEF_RUNS=168 THIEF_STEPS=400 pytest tests/test_stage4_thief.py
```
