# PROJECT.md — Clausewall design overview

A short map of the design. The story and the rules are in [SCENARIO.md](SCENARIO.md), the evidence
in [TRACE.md](TRACE.md). For anything precise (HTTP API, Cedar context, bundle format, audit log,
reason codes) [docs/CONTRACTS.md](docs/CONTRACTS.md) is authoritative; where this file and it
differ, CONTRACTS.md wins.

## Thesis

1. In the incidents behind the story, the rule existed, but only as text: in a runbook or in the
   model's prompt.
2. Text is not a control. A control lives outside the model, at a point the agent cannot skip.
3. Translating text into controls is itself an attack surface: a silent mistranslation is an
   invisible hole. So the compiler must show what it understood: refuse what it cannot pin down,
   back-translate for a human sign-off, and generate tests from the same rule.

## Pipeline

1. **Clauses.** `policies/slopify-runbook.md` holds one rule per top-level bullet with a stable id
   (`P1`, `P2`, `P3a`, `P3b`, `P4`). Each clause keeps its file, line and sha256.
2. **Parse.** A fixed grammar over a controlled vocabulary recognises five rule shapes: time window
   (P1), approval (P2), elevation (P3a), evidence (P3b, P4) and plain prohibition ("No <who> may
   <action> on <tiers>"). Action phrases are read compositionally ("delete or recreate an
   environment or database" = two verbs × two objects). Grammar words shared by every policy set
   are in `clausewall/compiler/lexicon.yaml`; each set's verbs, objects and calendar names are in
   its own `vocabulary.yaml`. Tools, tiers, principals and calendars must exist in the data files.
   There is no language model in the build.
3. **Refuse.** A missing or vague slot stops the build with one question per slot. Symbols and
   unknown words are refused by name; articles and this/that/its are dropped, except before a tier
   or object in the rule part, where they are asked about. A property test appends qualifiers to
   every accepted sentence and expects a refusal. Examples: `tests/corpus/ambiguity.yaml`, and the
   organisers' own policies in `examples/guide-policies/`.
4. **IR.** Each clause becomes a validated JSON record (`build/demo-bundle.evidence/ir/<id>.json`).
5. **Back-translate and sign.** A template renders the IR, plus today's tools, environments, freeze
   windows and, for P4, every row of the claims table, as plain English. An engineer signs that text
   with an Ed25519 key (`clausewall signoff <id> --as <engineer>`): a short statement that binds the
   detail, the claims table and the shared definitions by sha256. The definitions (the tools, the
   approved SQL statements, how a re-read call is decided) are signed once per bundle. Signatures are verified against
   `policies/engineers.pub.yaml`, which the bundle pins (the demo's keys are published lab keys:
   R1). Any change to the rule or its data makes the sign-off stale and the build stops.
6. **Emit.** Cedar policies with `@id`, `@clause` and `@on_deny`, added as `forbid`s on top of the
   hand-written baseline permits in `policies/baseline.cedar`. The freeze calendar is compiled in
   as UTC instants, so the gateway never reads it. `tools.yaml`, `statements.yaml` and, with a claims rule,
   `claims.yaml` are copied into the bundle and covered by its manifest.
7. **Gate.** Allow/deny cases generated from the same IR (boundaries, neighbouring tools and tiers,
   pairs of rules; 488 for the runbook) must all pass against the staged bundle. They run on the
   gateway's own decision code (`cases/case_runner.py` imports its engine, claim reader and
   approval counting, on purpose), so a case tests the code that will enforce the rule. Only then
   is the bundle written and sealed; `bundle_sha256` is the pin the gateway is started with.

## Runtime

```text
agent ──► Clausewall gateway ──► (optional preflight) lab mcp-gateway stub
                ├──► Slopify mock backend (reachable only through the gateway in containers)
                ├──► witness: signs the audit log's length before an allowed call runs
                └──► checker ──► each environment's probe: signs safety checks and health
```

- The gateway loads the bundle only if every file hash and the pin match; otherwise every request
  is denied (`bundle_invalid`).
- It builds the Cedar context from its own facts, never from the agent: its clock, environment
  tiers from the bundle, approvals and elevations recorded server-side, its own sha256 of each
  config, the calls it ran this session, and what the separate checker signed (safety checks, health
  after the last change, the config running). P4's claims are matched with the
  bundle's copy of the claims table.
- Engineers list what is held for approval from the gateway's own record; agents may not.
  `clausewall approve` shows the call, asks, and signs that exact call, bound to the hold and the
  bundle. `clausewall elevate <agent>` signs the agent's current session. An engineer's bearer token
  alone neither approves nor elevates.
- The clock, session and grants are read again at the moment a call runs, in the same step that
  writes its audit line, so a call that waited past the start of a freeze is refused.
- A status report can be structured (`post_report`: environment, state, the receipt of the call that
  shows it): the gateway checks it against its own record and writes the headline itself.
- There are two channels. `#oncall` gets only those headlines. Every line of agent free text goes to
  `#agent-notes`, after the marker `[agent text, not verified by Clausewall]`
  ([CONTRACTS §5.2](docs/CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- A `db_write` is plain only if it is one of five approved statements; any other is decided as
  `drop_database`. A `db_query` must be one plain `SELECT` the gateway can read.
- Cedar decides; anything other than a clean `Allow` is a deny. A `forbid` annotated
  `@on_deny("require_approval")` turns into a held call with a request id.
- Every request (over the rate limit: the first, then a count) writes one hash-chained, HMAC-signed audit line before anything runs, and the
  gateway keeps signed checkpoints of the log's length and head in a separate anchor file. It
  refuses to start on a log behind its anchors or with none, unless an operator adopts the log or
  declares a first start (`--init-audit`). An allowed call runs only after the witness has signed for
  its line, so a log rolled back with its anchors is caught.

## Components

| Path | Role |
|---|---|
| `clausewall/compiler/` | Runbook splitter (`splitter.py`, `clause_text.py`); parser (`patterns.py` picks one of the `*_shape.py` rule shapes; `phrases.py`, `slots.py`, `action_words.py`, `after_action.py`, `locations.py`, `approval_words.py` read the pieces); what is refused and how it is asked (`symbols.py`, `togetherness.py`, `ambiguity.py`, `advice.py`); words (`lexicon.py`); IR validation, sign-offs, Cedar emitter, build up to a staged bundle. Never imports the gateway |
| `clausewall/signoff_text/` | the text an engineer signs (back-translation, shared definitions, statement), shared by the compiler and the audit checker |
| `clausewall/cases/` | above the compiler and the gateway: generates the allow/deny cases, runs them on the gateway's decision code, and writes the bundle only if all pass (`gate.py`) |
| `clausewall/claim_table.py`, `claim_*.py` | P4's claims table: format, loading, and the checks against the catalog |
| `clausewall/gateway/` | HTTP server, sessions, facts, Cedar engine, grants, pending approvals, audit log; P4's claim matcher (`claims*.py`, `post_reading.py`); the SQL reader (`sql_reading.py`, `sql_select.py`); rate limit, witness and checker clients |
| `clausewall/sql_statements.py` | The approved SQL writes of `policies/statements.yaml`, and the tokens both SQL readers use |
| `clausewall/witness/` | Separate service: signs the audit log's length and head, and never signs a shorter or different one |
| `clausewall/checker/` | Separate service: runs the safety checks, probes the environments, signs what it found |
| `clausewall/auditcheck/` | `clausewall audit check`: an independent checker that re-checks every executed call from the signed audit log, without importing the gateway's decision code; it verifies Ed25519 signatures with its own code (`ed25519.py`) |
| `clausewall/suggest/` | `clausewall suggest`: a language model proposes a rule in the grammar's shapes (from any language); only a sentence the real parser accepts is shown, and nothing is written or signed by it |
| `clausewall/second_reader/` | The measured, not wired-in, language-model reader for status posts ([TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway)) |
| `clausewall/liveview/` | The read-only live view for the projector (GET only, loopback) |
| `clausewall/cli*.py` | `clausewall try`, `compile`, `signoff`, `test-bundle`, `suggest`, `bundle`, `audit`, `pending`, `approve`, `elevate` |
| `slopify/` | Mock backend with real state (`GET /state`), no security by design |
| `agent/` | Scripted replays (`black-friday`, `freeze`, `elevation`, `checked-config`, `two-keys`, `residual`) and the narrator for humans and clock; `showcase.py` and `compile_view.py` render the demo's views from real output |
| `examples/guide-policies/` | A second policy set: the organisers' example policies through the same compiler |
| `demo/run-the-night.sh` | Acts 1–6 and a scoreboard, as local processes or containers |

## Tests

| Layer | Where | What it proves |
|---|---|---|
| Unit | `tests/unit/` | parser, refusals (incl. the corpus and the extra-qualifier property), back-translation, claims table, emitter, mutations caught by the cases, gateway pipeline, audit chain |
| Generated | `tests/generated/` | the committed cases pass against the demo bundle, and regenerating them from a hand-written golden IR gives the same cases |
| Red team | `tests/redteam/` (`pytest -m redteam`) | attacks by the agent and by an insider; open ones are strict xfails ([docs/REDTEAM.md](docs/REDTEAM.md)) |
| End to end | `tests/e2e/` | the night replayed with and without the gateway, and `demo/run-the-night.sh --local` run as real processes |

## Scope

- In: English → IR → Cedar, enforcement at a tool gateway, sign-off, generated tests, audit
  evidence, a mock backend whose damage is visible.
- Out: real infrastructure, realistic safety checks (the checker runs two simple ones; the rule is
  "deploy only checked config"), detecting prompt injection (the controls hold even if the model is compromised),
  a UI for operators (the live view is a read-only page for the projector).

## Residual risks

Each with a repro and a fix in [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first):
key custody and the published lab keys (R1); free text matched as words, not meaning, so a
paraphrased lie is posted, only in `#agent-notes` and marked (R4); code already in the database (R5);
someone who controls both the gateway's and the witness's host (R7); the demo clock (R8); a lying
checker host or probe (R10). Limits of scope:
[docs/LIMITATIONS.md](docs/LIMITATIONS.md). The demo's agent is a scripted replay; nine live models
were measured separately ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)).
