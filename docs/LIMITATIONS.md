# Clausewall limitations

What Clausewall does not do, the most important first. The risks an attacker can use (R1 to R12) are
described in full, with their tests and what would close each, in
[REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first).

## Residual risks, in one line each

- **R1. Keys.** Whoever holds an engineer's private key is that engineer. Keys are not rotated,
  revoked or kept in hardware, and the demo's lab keys are public (`lab/keys/`). Whoever can change
  both the key file and the pin decides what runs. Deleting a clause with its sign-off and its signed
  removal shows only in version control.
- **R4. P4 reads words, not meaning.** A lie worded outside the claims table is delivered, with no
  evidence, but only after the marker `[agent text, not verified by Clausewall]`. The demo shows one
  in Act 5. A reader who ignores the marker is misled. The channel name is checked (letters, digits,
  `.`, `_`, `-`) and read for claims, but it is not marked.
- **R4, the other side.** 22 of 130 honest live posts are refused, on purpose.
- **R4, denied failures.** "No errors" is a claim; "no incident ticket" is not. So "No outage has been
  declared on prod-checkout" is delivered, marked, even from a liar. So is "No customer-facing issues
  remain on prod-checkout": a miss.
- **R5. SQL is read, not understood.** Code already in the database (a view, trigger, operator) still
  runs; `WHERE tenant = 'acme'` counts as pinned although it may match every row; some vendor words are
  lists that can miss one (`SELECT 1 BACKUP DATABASE ...`).
- **R5, the other side.** A write of a shape the reader does not know needs two approvals on
  production, even when it is honest: `WHERE id = 0`, a subquery beside a pin, an upsert with
  `now()`, `CREATE TABLE ...` with `ENGINE=`, `WITH (...)` or `PARTITION OF`, `INSERT ... UNION`,
  `ADD CONSTRAINT ... NOT VALID`. The shapes are in
  [CONTRACTS.md §6.1](CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy).
- **R7. The audit log.** Someone who can write the log and its anchor file can roll both back
  together; whoever holds the receipt key can forge both. Up to 31 lines after the newest anchor can
  be dropped. Only an anchor copy kept off the host catches this.
- **R8. The demo clock.** Whoever holds the operator token controls time, and so the freeze. Never use
  it in production.
- **R10. The backend is believed** when it says checks `passed` or an environment is `healthy`.
- **R9, R11, R12.** No rate limiting; the mock backend has no authentication, so the network is the
  control; the live view checks the hash chain, not the signatures (`clausewall audit verify` does).

## A call that has started is not stopped

A call is decided at the moment it runs, so one that waits past the start of a freeze is refused. One
already running at the backend when the freeze starts is not recalled; the log shows when it was
decided and when it completed.

`clausewall audit check` allows 30 seconds between the two. A call that takes longer across the start
of a freeze, or a real clock that is set back, can be reported as a violation although the gateway was
right.

## P3b proves the checks passed, not that they are enough

Azure Front Door's outage of 29 October 2025 came from a change that passed every validation and
crashed the edge later ([SCENARIO.md section 10](../SCENARIO.md#10-real-incidents-behind-the-story)).
A gateway enforcing P3b would have let it through.

## Conditions the grammar cannot check

A rule can depend only on what the gateway records: a declared calendar window, approvals by
engineers, an elevation, and recorded evidence (the safety checks passed, the action was executed).
Anything else is refused with a question that names it, never dropped:

- a rate, a cooldown, a minimum age, a date, or "15 minutes before a change freeze";
- "if production is unhealthy", "after the freeze", "outside development";
- one window of a calendar ("the black friday freeze"): a rule uses every window of its file;
- a rule that restricts engineers only: they never call tools through the gateway;
- a symbol the grammar does not read, and "may not all ..." or "and" between forbidden actions, which
  can mean each or only together.

An approval count higher than the engineers available is a compile error. That is checked against
today's inventory, and not again until the next build.

## English only

The compiler refuses a clause with a non-ASCII letter, and P4 refuses a post with one, so neither is
ever half-read. In posts, check marks (✅ 👍) read as "ok", a claim that needs evidence, and a few
decorations (🚨 🔍 ⚠) as nothing; any other emoji makes the post unreadable. Another language written
in plain ASCII letters is not recognised (R4).

`clausewall suggest "<rule>"` asks a language model to rewrite a rule into the grammar's English.

- It only proposes. The sentence must still pass the compiler and be signed by an engineer, so a
  prompt injection can at most produce a bad proposal.
- Every proposal is labelled "meaning NOT checked". Word lists (`clausewall/suggest/crosscheck.py`)
  warn about some reversals: a tier or number left out, a lost condition, a permission turned into a
  prohibition. They prove nothing about a proposal that passes them.
- It needs a model key and takes `--max-usd`. `--provider fake` runs offline, with keyword matching.
- `--translate [LANGUAGE]` also translates the read-back, for reading only: the engineer signs the
  English.

## What the runbook splitter reads

A rule must be a top-level bullet with a bold id. If the runbook marks a rules section, only that
section holds rules; otherwise the whole file does.

- **In the rules section**, other prose stops the build if it reads as a rule or names a tier, an
  operation or an earlier clause id. The rest is not enforced: the build prints it as
  `warning [ignored text]` and goes on. "Agents stay off the freeze calendar's systems" is such a
  sentence, so read the warnings.
- **Outside it**, the build stops only at a line with a bold rule id, or with a rule word beside an
  agent, a tier, an operation or a clause id. "Nobody touches prod on Fridays" passes as
  documentation, with no warning.
- **Markdown**: it follows a subset of CommonMark (`clausewall/compiler/markdown_blocks.py`). Block
  quotes, link reference definitions, deeper nesting and HTML blocks other than comments are read as
  plain lines.
- **Assumptions**: where a sentence leaves something unsaid, such as whom "Do not drop ..." binds, the
  read-back lists it as "Assumed" for the engineer to check before signing.

## One approval window per bundle

All approval rules in one runbook must use the same window; two different ones stop the build
(`conflicting_parameter`). Likewise, P4's window for "an elevation is current" must equal P3a's, so
changing P3a's window means changing the claims table and signing P4 again.

## One call at a time

Each tool call is decided on its own, from facts the gateway holds. Five of the organisers' eight
example policies need facts it does not have (recurring hours, data labels, code scans, timers,
argument values); [examples/guide-policies/](../examples/guide-policies/README.md) says where each
would belong.

## The demo's agent is scripted

`agent/scenarios.py` fixes every call, so the night is reproducible. `agent/live/` runs real models
through six scenarios with and without the gateway
([TRACE.md section 14](../TRACE.md#14-a-live-model-through-the-gateway)): nine models, three to five
runs per cell. One synthetic environment and one prompt show patterns, not a ranking.
