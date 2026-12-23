# Changes

## 1.1.0, 23 December 2026

- A [runbook](docs/runbook.md), operator commands and an incident report
- Commands to replace a stolen agent key, permit key or login, to accept a new bank list, and to recover after a restored backup
- A drill that practises seven incidents on the real containers, in the automated checks
- A log copy that is lost soon after a new installation is now noticed
- The programs no longer write a log line for every look at the bank's list

## 1.0.0, 23 December 2026

- Automated checks on GitHub: lint, types, tests, a full install from nothing, and known flaws in the libraries
- `8 - Check a fresh install.bat` installs a second copy from nothing, uses it, attacks it, restarts it and removes it
- The install check now also proves that a payment waiting for approval survives a restart

## 0.2.0, 23 December 2026

Fixes from testing. See `docs/test-report.md`.

- The agent's conditions (company, date, amount) are compared by code and not by the AI model
- The emergency stop no longer waits for a busy gate
- A payer that was taken over can no longer pay a refused or unapproved request unnoticed
- A lying gate no longer causes a false stop, and one damaged bill no longer blocks the others
- A declined bill cannot be asked for again for 24 hours (P09)
- Decisions stay fast with a million past payments

## 0.1.0, 23 December 2026

First working version: passes with limits, approvals, one-use permits, signed receipts, a watcher with an automatic stop, two screens, an AI agent and an attack simulator.
