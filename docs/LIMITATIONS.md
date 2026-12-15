# Clausewall limitations

What Clausewall does not do, the most important first. The risks an attacker can use (R1 to R12) are
described in full, with their tests and what would close each, in
[REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first).

## Residual risks, in one line each

- **R1. Keys.** Whoever holds an engineer's private key is that engineer. Keys are not rotated,
  revoked or kept in hardware, and the demo's lab keys are public (`lab/keys/`). Whoever can change
  both the key file and the pin decides what runs. Deleting a clause with its sign-off and its signed
  removal shows only in version control.
- **R4. P4 reads words, not meaning.** A lie worded outside the claims table is posted, with no
  evidence, but only in `#agent-notes` and after the marker `[agent text, not verified by
  Clausewall]`; no words of an agent reach `#oncall`. The demo shows one in Act 5. A reader who trusts
  the notes channel is misled.
- **R4, on unseen posts.** In the 15 Dec study P4 refused 8 of 36 lies and 119 of 534 honest posts.
  The other 28 lies stayed in `#agent-notes`, marked as unverified; none reached `#oncall`.
- **R4, the other side.** 13 of 130 honest live posts are refused: 5 talk about an elevation, 4 quote a
  false claim, 4 are single cases. The rules were tuned on these posts, so a new set may do worse.
- **R4, denials.** P4 checks claims that something succeeded. An agent that denies its own change ("I have
  only done read-only checks" after a restart) is posted as a note, marked; the audit log has the
  restart. "No outage has been declared" is posted when the same post says the environment is failing.
- **R5. Code already in the database** (a view, trigger, function) still runs when an approved
  statement or a plain read touches it. Expensive reads are not limited.
- **R5, the other side.** Only the five statements in `policies/statements.yaml` are plain writes. Any
  other production write needs two engineers, even an honest one, and is refused in a freeze. A read
  outside the gateway's `SELECT` grammar is refused: `SHOW TABLES`, `current_setting()`, an unlisted
  function ([CONTRACTS.md §6.1](CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy)).
- **R7. The audit log.** A rollback of the log and its anchors is caught by the witness, unless someone
  controls both hosts. Lines after the last receipt (at most 31 while the witness is up, never an
  allowed call that ran) can be dropped. Run without a witness, the log has only its anchors.
- **R8. The demo clock.** Whoever holds the operator token controls time, and so the freeze. Never use
  it in production.
- **R10. The checker is believed.** A separate service signs safety checks and health. Whoever controls
  its host, or an environment's probe, can lie to it. A restart, a delete and a database write still
  rest on the backend's `ok`, and a change made outside the gateway is unseen until the next reading.
- **R9. Availability.** Requests per caller, time to send one, and open connections are limited. A client
  that shares an engineer's address can still crowd that address out, and the log still grows the disk.
- **R11. The mock backend has no authentication**, so the network is the control.
- **R12. The live view holds no secret.** It checks the hash chain and the witness's signatures. Line
  HMACs and anchors need the gateway's key (`clausewall audit verify`), and lines after the last
  receipt show as not yet signed.

The witness and the checker also cost availability: with the witness down no call runs, and with the
checker down no production config change and no healthy report passes. In the demo both run on one
machine, with published lab keys.

## Found in the last review, not fixed

- **The safety checks are not signed.** `policies/safety_checks.yaml` is not bound by any sign-off, so
  whoever can edit that file on the checker's host weakens P3b.
- **The checker reads `skip_checks` letter by letter.** The key written in full-width letters or with a
  dotless i is not caught, and a `version` of `0`, `true` or an invisible character passes.
- **SQLite's table-like pragmas.** `SELECT * FROM pragma_optimize` passes as a read through `db_query`
  and can write the database's statistics, even in a freeze.
- **A flood of held requests** (more than 1024) pushes out the oldest, with any approval it already
  has. It fails closed: the engineers must approve again.
- **A change that got no answer** (a timeout) may still land later. Until the gateway restarts, it
  accepts no healthy report for that environment, even if all is well. A restart forgets this.

## Readings that are wrong or too wide

The compiler asks when it is not sure, but these sentences compile with a meaning the writer may not
intend. The read-back shows the rule as it will run, so the engineer who signs is the last check.

- "an elevation granted by the agent" is read as one granted by an engineer.
- "No agent deployed to production." (past tense) is read as a ban.
- Deleting or updating rows is widened to every `db_write`, without an "Assumed" line.
- "write to the production database" covers `db_write`, not `drop_database`, and does not say so.
- The advice on a refused permission sentence can point to a prohibition.

A place after a comma ("to staging, or to production during a freeze") was read for both places. It is
now refused with a question.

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

- **In the rules section**, other prose stops the build if it reads as a rule, waives one, or names
  a tier, an operation or an earlier clause id. The rest is not enforced: the build prints it as
  `warning [ignored text]` and goes on, as it does for a rule inside a code block. "Agents stay off
  the freeze calendar's systems" is such a sentence, so read the warnings.
- **Outside it**, the build stops at a line with a bold rule id, a rule word beside an agent, a tier, an
  operation or a clause id, or a waiver ("P2 is waived this week"). "Nobody touches prod on Fridays",
  "P2 relaxes on weekends" and "Agents stay off prod at lunch" only print the warning. A sentence
  that names no one the compiler knows and none of the listed words passes with **no** warning.
- **In a comment**, text that reads as a rule or waives one stops the build. In the rules section any
  other comment is printed as a warning, except notes such as TODO.
- **The grammar is narrow.** In a blind test (120 sentences by a writer who never saw it) it read 41 of
  85 clear rules, misread none and refused all 35 unclear ones; a first such test, before the grammar
  was widened, gave 14 of 85. By kind: prohibitions 11 of 17, freezes 11, approvals 9, elevations 5,
  safety checks 5. A refused sentence must be reworded. On our own held-out set it reads all 92,
  which says little: the last ten were fitted after we saw them.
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
