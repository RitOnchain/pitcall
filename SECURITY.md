# Security

Pitcall takes spoken orders and runs a server on your computer, so reports
are taken seriously.

## Reporting

Please don't open a public issue for a security problem. Use GitHub's
**Report a vulnerability** button on the Security tab of this repo (a private
advisory), or send a DM to [@RitOnchain](https://x.com/RitOnchain) on X.
Include what you did, what happened and what you expected. Expect a first
reply within a few days.

Only the latest release gets fixes.

## What counts

- Anything that lets a web page, another program or a model place, confirm or
  change an order without the trader.
- Anything that gets an order past `RISK_LIMITS.yaml`.
- Anything that reads the account, the journal or a key from outside this
  computer.
- A key or other secret appearing in an error, a log or the journal.

## The design, in short

- The server listens on 127.0.0.1 only, checks the Host header, requires a
  per-session token and refuses WebSockets from other origins
  (`src/pitcall/server/app.py`).
- The cockpit loads nothing from the network; its content security policy
  forbids it.
- A model can only write lines in the command grammar. Its orders wait for
  the trader's confirm, and it cannot confirm, cancel or resume
  (`src/pitcall/desk.py`, `src/pitcall/commands.py`).
- This version has no code that sends an order to an exchange, and no place
  to enter an exchange key.
- Keys for models and speech-to-text are read from the environment at call
  time, never written to disk, and scrubbed from every error and log line
  (`src/pitcall/secrets.py`).
