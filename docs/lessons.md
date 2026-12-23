# Lessons learned

## What worked

- **Assuming that the agent will be fooled.** qwen3 asked to pay the thief in 5 of 48 final trick runs. It did not matter, because the rules are outside the model.
- **Letting code do what code is good at.** The model reads the request, and code compares dates and amounts. That took it from 69 to 91 correct of 100. Better instructions alone took the practice score only from 69 to 79, and it still paid wrong bills.
- **Checking twice.** The payer does not believe the gate, and the watcher does not believe the payer.
- **A practice set and a final set.** Without the second, I would have reported 92 and believed it was the real number.

## What did not

- **Passing tests felt like proof.** 136 tests passed before stage 4, which then found nine problems.
- **I tested attacks more than mistakes.** A wrong bill paid by an honest agent is more likely than a theft, and the first version barely looked at it.
- **My practice requests were too tidy.** They had Hinglish, but only with clear words such as "bijli". "Current bill", as many people in India call the electricity bill, first came up in the final set, and was misread twice.
- **I wrote the runbook last.** It found five more gaps, and two of them were in the design.

## What I would do from the start next time

1. Write the runbook with the design.
2. Write the 100 plain requests before the agent, in the words customers really use.
3. Decide for every rule what happens to it after a restored backup.

# Version 2 list

In order of value. Nothing here is started.

| | Idea | Why |
|---|---|---|
| 1 | **Show the customer what the agent understood** before a first payment to a company | Wrong bills are the most likely harm left |
| 2 | **More Hinglish and Kannada requests** in the tests, collected from real people | 2 of 100 final requests paid something extra because of one phrase |
| 3 | **Count lost payments after a restore**, using the bank's list | Today the limits forget them |
| 4 | **The permit key in a hardware store**, with a limit of its own at the bank | The first payment with a stolen key still succeeds |
| 5 | **A second step at login**, such as a passkey | A stolen customer login can create a pass |
| 6 | **Two people for operator commands and for restarting** | One person can do both today |
| 7 | **Replace the receipt key**, while old receipts can still be checked | There is no command for it today |
| 8 | **Compare with AP2 and the UPI rules for delegated payments**, line by line | Shows what a real one would need |
| 9 | **A real bank's test system** | The pretend bank is the biggest assumption left |
