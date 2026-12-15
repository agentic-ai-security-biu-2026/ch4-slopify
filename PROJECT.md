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
2. **Parse.** A fixed grammar over a controlled vocabulary (`clausewall/compiler/patterns.py`,
   `phrases.py`, `lexicon.py`) recognises five rule shapes: time window (P1), approval (P2),
   elevation (P3a), evidence (P3b, P4) and plain prohibition ("No <who> may <action> on
   <tiers>"); approval and elevation also have "without" forms ("no agent may … without approval
   from …"). Action phrases are read compositionally ("delete or recreate an environment or
   database" = two verbs × two objects). The grammar words shared by every policy set are in
   `clausewall/compiler/lexicon.yaml`; each policy set's verbs, objects, action phrases and
   calendar names are in its own `vocabulary.yaml`. Tool groups, environment tiers, principals and
   calendars must exist in `tools.yaml`, `inventory.yaml` and `freeze.yaml`. There is no language
   model in the build.
3. **Refuse.** A missing or vague slot (which actions, which tiers, how many approvers, how recent),
   or any word the grammar cannot account for, stops the build with one question per slot; nothing
   is accepted by dropping words (a property test appends qualifiers to every accepted sentence and
   expects a refusal). Examples: `tests/corpus/ambiguity.yaml`, and the organisers' own example
   policies in `examples/guide-policies/`.
4. **IR.** Each clause becomes a validated JSON record (`build/demo-bundle.evidence/ir/<id>.json`).
5. **Back-translate and sign.** A template renders the IR, plus today's tools, environments,
   freeze windows and, for P4, every row of the claims table (`policies/claims.yaml`), as plain
   English. An engineer signs that exact text with an Ed25519 key
   (`clausewall signoff <id> --as <engineer>`: a short statement, the Summary and Assumed lines,
   binding the detail, the claims table and the shared definitions by sha256; the definitions, how
   SQL is read and how a re-read call is decided, are signed once per bundle with `clausewall
   signoff --definitions`); the signature is recorded in `policies/signoff.json` and verified against the public keys in `policies/engineers.pub.yaml`,
   which the bundle pins (the demo's keys are published lab keys: R1). Any
   change to the rule or to the data it depends on makes the sign-off stale and the build stops.
6. **Emit.** Cedar policies with `@id`, `@clause` and `@on_deny`, added as `forbid`s on top of the
   hand-written baseline permits in `policies/baseline.cedar`. The freeze calendar is compiled in
   as UTC instants, so the gateway never reads it. `tools.yaml` and, with a claims rule,
   `claims.yaml` are copied into the bundle and covered by its manifest.
7. **Gate.** Allow/deny cases generated from the same IR (boundaries, neighbouring tools and tiers,
   pairs of rules; 483 for the runbook) must all pass against the staged bundle. They run on the
   gateway's own decision code (`cases/case_runner.py` imports its engine, claim reader and
   approval counting, on purpose), so a case tests the code that will enforce the rule. Only then
   is the bundle written and sealed; `bundle_sha256` is the pin the gateway is started with.

## Runtime

```text
agent ──► Clausewall gateway ──► (optional preflight) lab mcp-gateway stub
                │
                └──► Slopify mock backend (reachable only through the gateway in containers)
```

- The gateway loads the bundle only if every file hash and the pin match; otherwise every request
  is denied (`bundle_invalid`).
- It builds the Cedar context from its own facts, never from the agent: its clock, environment
  tiers from the bundle, approvals and elevations recorded server-side, its own sha256 of each
  config, and what it observed per environment (successful calls this session, its own latest
  `get_health` after the last change, the config it saw applied). P4's claims are matched with the
  bundle's copy of the claims table.
- Engineers list what is held for approval (`POST /pending`, `clausewall pending`) from the
  gateway's own record before approving (`clausewall approve` shows the call, asks, and signs
  that exact call, bound to the hold's nonce and the bundle, with the engineer's Ed25519 key, after
  checking that what it showed matches what it signs; the gateway counts only an approval whose
  signature verifies against the pinned key); agents are refused that listing. An elevation is
  signed the same way (`clausewall elevate <agent>` signs the agent's current session); an
  engineer's bearer token alone neither approves nor elevates.
- A status report can be structured (`post_report`: environment, state, the receipt of a
  `get_health`): the gateway checks it against its own reading and writes the headline itself.
- Only the gateway puts a status on the channel: every line of agent free text (a `post_status`,
  a report's note) is delivered after the marker `[agent text, not verified by Clausewall]` and
  stored `verified: false`; only the gateway's headline is `verified: true`
  ([CONTRACTS §5.2](docs/CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- Cedar decides; anything other than a clean `Allow` is a deny. A `forbid` annotated
  `@on_deny("require_approval")` turns into a held call with a request id.
- Every request writes one hash-chained, HMAC-signed audit line before anything runs, and the
  gateway appends signed checkpoints of the log's length and head to a separate anchor file; it
  refuses to start on a log that is behind them, on a non-empty log with no anchor file unless
  an operator adopts it (`clausewall audit adopt`), or on an empty log with no anchors unless the
  operator declares a first start (`--init-audit` or `CLAUSEWALL_AUDIT_INIT=1`).

## Components

| Path | Role |
|---|---|
| `clausewall/compiler/` | clause splitter, parser (`patterns.py` rule shapes, `phrases.py` slot phrases, `lexicon.py` shared grammar words plus the policy set's vocabulary), IR validation, sign-offs, Cedar emitter, build up to a staged bundle; never imports the gateway |
| `clausewall/signoff_text/` | the text an engineer signs (back-translation, shared definitions, statement), shared by the compiler and the audit checker |
| `clausewall/cases/` | above the compiler and the gateway: generates the allow/deny cases, runs them on the gateway's decision code, and writes the bundle only if all pass (`gate.py`) |
| `clausewall/claim_table.py` | P4's claims table: format, loading, and the checks against the catalog |
| `clausewall/gateway/` | HTTP server, authentication and sessions, facts, claim matcher (P4), Cedar engine, grants, pending approvals, audit log |
| `clausewall/auditcheck/` | `clausewall audit check`: an independent checker that re-derives every decision from the signed audit log, without importing the gateway's decision code; it verifies Ed25519 signatures with its own code (`ed25519.py`) |
| `clausewall/suggest/` | `clausewall suggest`: a language model proposes a rule in the grammar's shapes (from any language); only a sentence the real parser accepts is shown, and nothing is written or signed by it |
| `clausewall/second_reader/` | The measured, not wired-in, language-model reader for status posts ([TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway)) |
| `clausewall/liveview/` | The read-only live view for the projector (GET only, loopback) |
| `clausewall/cli*.py` | `clausewall compile`, `signoff`, `test-bundle`, `bundle`, `audit`, `pending`, `approve`, `elevate` |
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
- Out: real infrastructure, real safety checks (we enforce the rule "deploy only checked config",
  not the checks), detecting prompt injection (the controls hold even if the model is compromised),
  a UI for operators (the live view is a read-only page for the projector).

## Residual risks

Listed, most severe first, with a fix for each, in [docs/REDTEAM.md](docs/REDTEAM.md). In short:
key custody and the published lab keys behind the signed sign-offs, approvals and elevations (R1, narrowed),
free-text claims matched as words, not meaning (R4: a paraphrased lie is delivered only as marked
unverified agent text; false status delivered as verified: 0), SQL read
conservatively, not understood (R5, narrowed), a log and its anchors rolled back together by the
key holder (R7, narrowed), and the demo clock (R8).
Limits of scope that are not attacks: [docs/LIMITATIONS.md](docs/LIMITATIONS.md). The agent in the
demo is a scripted replay, not a live model; nine live models were measured separately
([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)).
