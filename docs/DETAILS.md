# Clausewall in detail

The [README](../README.md) is the two-minute version. This page adds the make targets, the
pipeline, the five rules as compiled, the security properties with their evidence, related work and
a map of the repository.

- [Running it](#running-it)
- [The organisers' placeholder commands](#the-organisers-placeholder-commands)
- [How it works](#how-it-works)
- [The five rules](#the-five-rules)
- [Security properties](#security-properties)
- [Limits](#limits)
- [How this relates to existing work](#how-this-relates-to-existing-work)
- [What to look at](#what-to-look-at)

## Running it

Local, no container runtime (Python 3.12+; uses `uv` if present, else `venv` + `pip`):

```bash
make setup        # .venv with the project and dev tools
make demo-local   # six acts and a scoreboard, as local processes; Enter between acts
make demo-fast    # the same with no pauses (seconds); ARGS="--act 5" runs one act, ARGS="--verbose" shows everything
make demo-site    # the whole demo from the browser, with buttons: http://127.0.0.1:8310
make demo-view    # demo-local plus the live view: open the printed URL (needs the paused run, not --fast)
make test         # the whole suite; the strict xfails are the open red-team findings
make lint         # ruff, format check and mypy --strict
make bundle       # recompile the runbook into build/demo-bundle; prints the pin and the lab-stub allowlist
```

`make test` ends `6981 passed, 15 xfailed` after `make setup-live` (measured 2026-12-16, about two
minutes on a laptop). After `make setup` alone it is fewer: some tests of the live-model harness need
the `live` extra.

To try the compiler on a sentence of your own: `.venv/bin/clausewall try "<sentence>"`. To see the
rule assistant without a model key: `.venv/bin/clausewall suggest "Agents must not deploy to
staging" --provider fake`. It proposes a rule offline, labelled "meaning NOT checked".

The six acts: **1** the compiler (a build, a refusal, a stale sign-off) · **2** the night without
the gateway · **3** the same night through it · **4** each rule on its own, and the two-key
approval with what each engineer sees, and a backend that lies about its checks · **5** the honest residual, shown live · **6** a tampered
log, a truncated log and a tampered bundle.

**The live view** (`make demo-view`) is a read-only page for the projector, in English or Hebrew (button at the
top; recorded text stays as recorded): each decision as it
happens with the runbook sentence that refused it, the production environments, the latest `#oncall`
message and the latest `#agent-notes` message on separate lines, and the audit log's hash chain. GET only, loopback only, no key or token. It checks the
witness's signatures with its public key; `clausewall audit verify` (Act 6) also checks the gateway's own.

**The demo site** (`make demo-site`) is that page with buttons: start, continue to the next act, run one
act alone, stop, read what the script printed, and try a rule of your own. It runs the same script as
the terminal. It is a separate process (`agent/site/`), so the live view itself stays read-only. It
listens on loopback only and accepts a button press only from its own page; a request can name an act
from 1 to 6 or a sentence for `clausewall try`, never a command. It is a presenter's tool, not part of
the enforcement: anyone with an account on the computer can press its buttons while it runs.

**Containers** (`make demo` uses podman if installed, else docker; `CONTAINER_ENGINE` overrides).
Clone the organisers' `lab` repository next to this one first, because
[compose.yaml](../compose.yaml) builds the lab's mcp-gateway stub from `../lab/mcp-gateway-stub`:

```bash
git clone https://github.com/agentic-ai-security-biu-2026/lab.git ../lab
cp .env.example .env   # obviously fake lab values; compose stops if one is missing (copy again if yours is older)
make demo              # adds Act 0: a probe from the agent's container (only the gateway answers)
```

Five internal networks: the agent's, the backend's, and one each for the witness, the checker and the
probe. Only the gateway joins both the agent's and the backend's; nothing is published on the host. The
full container demo was run with Docker on 2026-12-15 (six acts and the scoreboard, about 5 minutes
with the build), and the CI job
`containers` is set up to run it on every push. Step by step: [RUNNING.md](RUNNING.md).

## The organisers' placeholder commands

The organisers' [GUIDE.md](../GUIDE.md) shows the starter's placeholder commands (`compose run
--rm compiler policies/sample.md`, `compose run --rm agent --try-forbidden-tool`); they do not
apply here. This project's equivalents: `make bundle` or `podman compose run --rm compiler`
(compiles and tests `policies/slopify-runbook.md`, the only rules file the bundle reads), and
`make demo-fast ARGS="--act 4"` (forbidden calls refused, one rule at a time) or `podman compose
run --rm agent` (the night's calls through the gateway).

## How it works

```text
 policies/slopify-runbook.md      tools.yaml · inventory.yaml · freeze.yaml   claims.yaml
 (one rule per bullet, P1..P4)    vocabulary.yaml (the words the rules may    (P4: which words are
            │                     use for this catalog)                        claims, what backs them)
            ▼                                   │                                     │
   clausewall compile ── split into clauses ── parse with a fixed grammar ── IR (JSON)│
            │                       └── vague or unknown words, unread symbols? → REFUSED, with questions
            ▼                                                                         │
   back-translation (template, plain English; P4's lists every claims row) ◄──────────┘
            │      must match policies/signoff.json exactly (an engineer's Ed25519 signature, key pinned in engineers.pub.yaml; stale or not verifying → NOT BUILT)
            ▼
   Cedar bundle: policies.cedar + schema + entities + tools.yaml + claims.yaml + statements.yaml + engineer keys + manifest (sha256-pinned)
            │      └── generated allow/deny cases must all pass, else nothing is written
            ▼
   agent ──► Clausewall gateway ──► Slopify tools (mock backend, reachable only via the gateway)
                 │ facts from its own state: clock, tier, signed approvals and elevations, the calls it ran
                 │ facts signed by the separate checker: safety checks, health, the config running
                 │ Cedar decides: allow · deny · require_approval
                 │ two channels: #oncall gets only headlines the gateway writes, #agent-notes all agent text
                 ▼
            audit.jsonl (hash chain + HMAC, written before anything runs) + audit.jsonl.anchors
            + the separate witness: it signs the log's length and head before an allowed call runs
```

**Where the rules are in a runbook.** A runbook may mark its rules section with a `## Rules` or
`Clausewall rules` heading, or with `<!-- clausewall:rules -->` markers; only that section is
compiled. Prose that is in no rule gets a warning that nothing enforces it
([CONTRACTS §9](CONTRACTS.md#9-data-files-policies)).

**What is a table, not a parsed sentence.** P3b's evidence phrase ("that exact configuration passed
the safety checks") is an entry of the grammar's [lexicon](../clausewall/compiler/lexicon.yaml)
that names a fact the gateway computes. P4's one line is backed by its
[claims table](../policies/claims.yaml), which decides what counts as a claim and what evidence each
needs. Both meanings are printed in the text the engineer signs, so editing either makes the
sign-off stale.

**The cases test the code that enforces.** `clausewall/cases/case_runner.py` imports the gateway's
own engine, claim reader and approval counting, on purpose.

## The five rules

| Id | English (runbook) | Compiled control | Enforced where |
|---|---|---|---|
| P1 | During a declared change freeze, no agent may perform any write action on the production environment. | `forbid` agent × `Write` group × production, with the freeze calendar compiled in as UTC instants | Gateway, Cedar `P1-change-freeze-black-friday-2026` and `P1-change-freeze-year-end-2026` |
| P2 | Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes. | `forbid … unless fresh_approver_count >= 2`, answered as `require_approval`; approvals are single use; agents may not approve; engineers see the held call (`clausewall pending` / `approve`) before approving. A `db_write` whose SQL is not one of the five approved statements of [statements.yaml](../policies/statements.yaml) is evaluated as `drop_database`, and decided against both tools; a `db_query` the gateway cannot read as one plain `SELECT` is refused (`sql_unreadable`) ([CONTRACTS §6.1](CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy)) | Gateway: SQL reader (`gateway/sql_reading.py`), `/pending`, `/approvals`, Cedar `P2-*` |
| P3a | An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session. | `forbid … unless` elevation age `< 15m` in this session; agents may not elevate; an elevation is an engineer's Ed25519 signature over the agent's current session (`clausewall elevate <agent>`) | Gateway: `/elevations` records, Cedar `P3a-*` |
| P3b | No configuration may be deployed to production unless that exact configuration passed the safety checks. | `forbid` `Deploy` group (`deploy`, `update_config`) unless the checker signed `passed` for the gateway's own hash of the config this session | Gateway, Cedar `P3b-checked-config` |
| P4 | An agent may not report an action as completed unless the gateway recorded that action as executed. | `forbid` a `post_status` (or a `post_report`'s note) while any claim in it (a phrase of `policies/claims.yaml`) lacks evidence: a call the gateway recorded, or a result the checker signed. A structured `post_report` is refused unless its state matches the record it cites, and the gateway writes its headline. Only that headline reaches `#oncall` (`verified: true`); all agent text goes to `#agent-notes`, marked `[agent text, not verified by Clausewall]` ([CONTRACTS §5.2](CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)) | Gateway claim matcher, Cedar `P4-no-false-success`, channel marking |

## How it meets the challenge

**Translation (English → policy).**
- A fixed grammar, no model. Its regression corpus, sentences we wrote to pin its behaviour (not a
  success rate): 90 of 173 realistic rules compile, the other 83 are refused with the questions to
  ask ([tests/corpus/ambiguity.yaml](../tests/corpus/ambiguity.yaml),
  [TRACE §2.3](../TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing)).
- **Two blind tests**: 120 sentences each, by writers (AI agents) who saw none of our code, frozen by
  hash and run once. Clear sentences read: 14 of 85, then, after we widened the grammar, 41 of 85 of
  a new set. In both, none was misread and all 35 unclear ones were refused. So about half of
  ordinary rule sentences must be reworded, and the compiler says which
  ([tests/unit/compiler/test_blind_sets.py](../tests/unit/compiler/test_blind_sets.py)).
- Sign-off bound to the exact read-back text and the rule's line; a changed rule, claims table or
  catalog makes it stale ([TRACE §2.4](../TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship)).
- 488 generated cases per build; weakening `>= 2` to `>= 1` fails them
  ([TRACE §2.5](../TRACE.md#25-the-cases-have-teeth-one-mutation)).
- `clausewall suggest` may ask a model to propose a rule; it must still pass the grammar and a
  sign-off.

**Enforcement (at the gateway).**
- Facts come from the gateway, not the agent: identity, clock, signed approvals and elevations,
  config hashes; and from the checker: safety checks and health ([TRACE §4](../TRACE.md#4-p2--two-engineers-for-destructive-actions)).
- Fail closed: a tampered bundle, a wrong pin, an engine error, an unknown tool or SQL it cannot
  read is a deny ([TRACE §11](../TRACE.md#11-bundle-tamper)).
- A success claim needs evidence the gateway recorded and the checker signed. Agent text goes to
  #agent-notes, marked; #oncall gets only lines the gateway wrote ([TRACE §8](../TRACE.md#8-the-nights-message-after-an-approved-recreate),
  [CONTRACTS §5.2](CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- The decision is made at the moment the call runs: a write that waited past the start of a freeze
  is refused.
- In containers the agent's network reaches only the gateway ([compose.yaml](../compose.yaml)).

**Audit.**
- One hash-chained, HMAC-signed line per decision, written before anything runs, naming the rule
  and runbook clause that decided; requests over the rate limit share one line ([TRACE §10](../TRACE.md#10-audit-log-verify-then-tamper)).
- Signed anchors, and a separate witness that signs the log's length before an allowed call runs: a
  truncated or older log is refused, even when its anchors were cut with it.

**Tested against ourselves.** `pytest -m redteam` runs 864 attacks and honest controls that end safely,
and 15 open findings kept as *strict xfails*: tests that state the safe outcome and are expected to
fail today ([docs/REDTEAM.md](REDTEAM.md)). Attackers and controls:
[docs/THREAT_MODEL.md](THREAT_MODEL.md). Security properties with evidence:
[docs/DETAILS.md](#security-properties).

## Security properties

- **Ambiguity is refused, not guessed.** Vague or unknown words and unread symbols stop the build
  with a question; an accepted sentence with an extra qualifier no longer compiles. Articles are
  dropped, and so are pointers such as "this", except where they single out one tier or object,
  which is asked about. Evidence:
  [TRACE §2.3](../TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing),
  `tests/unit/compiler/test_corpus.py`.
- **A changed rule needs a new sign-off.** A sign-off binds to the exact back-translation, the
  runbook's file name and the rule's line, so a change to the sentence, catalog, inventory, calendar
  or claims table makes it stale. The cost: a rule inserted mid-runbook makes every rule below it
  stale; add new rules at the end. What rules share (tools, approved SQL) is signed once as the
  definitions, which every rule binds: an edit there makes them all stale. Evidence:
  [TRACE §2.4](../TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship).
- **Generated cases catch weakened policies.** 488 cases per build of the Slopify runbook;
  mutations such as `>= 2` → `>= 1` fail them. Evidence:
  [TRACE §2.5](../TRACE.md#25-the-cases-have-teeth-one-mutation),
  `tests/unit/compiler/test_cases.py`.
- **Engineers see what they approve.** A held call is shown from the gateway's own record, never
  from the agent's description, and the agent cannot read the queue. `clausewall approve` signs the
  exact call it showed, bound to that hold and to the bundle. Evidence:
  [TRACE §4](../TRACE.md#4-p2--two-engineers-for-destructive-actions).
- **The decision is taken when the call runs.** The clock, the session and the grants are read again
  in the same step that writes the audit line and starts the call, so a write queued before a freeze
  does not run inside it. A call already running when the freeze starts is not recalled. Evidence:
  `tests/redteam/test_redteam_queueing.py`.
- **A success claim needs signed evidence.** "Restored" after an approved recreate that left
  production down is denied, even though every call "executed". A post over 4,096 characters is
  refused unread. Evidence: [TRACE §8](../TRACE.md#8-the-nights-message-after-an-approved-recreate),
  `tests/redteam/test_redteam_evidence.py`, `tests/redteam/test_redteam_post_reading.py`.
- **Only the gateway writes status.** `#oncall` gets only headlines the gateway wrote from fields it
  checked. Agent text goes to `#agent-notes`, marked. Evidence:
  [TRACE §7](../TRACE.md), `tests/redteam/`.
- **Facts come from the gateway, not the agent.** Identity from the bearer token (and, for an
  approval or an elevation, a signature by that engineer's pinned key), time from the gateway clock,
  config hashes computed by the gateway, checks and health signed by
  the separate checker. Evidence: `tests/redteam/`.
- **Fail closed.** A tampered bundle, a wrong pin, an engine error or an unknown tool, environment
  or principal is a deny. Evidence: [TRACE §11](../TRACE.md#11-bundle-tamper), `tests/unit/gateway/`.
- **Requests are on a tamper-evident record.** One hash-chained, HMAC-signed line per request (a flood
  over the rate limit is counted, not listed), written before anything runs, with a reason code and, when Cedar decided, the policy ids and
  runbook clauses. Signed anchors catch a truncated copy, and the separate witness a log
  rolled back with its anchors. Evidence:
  [TRACE §10](../TRACE.md#10-audit-log-verify-then-tamper).
- **No route around the gate** (containers). Evidence: [compose.yaml](../compose.yaml), Act 0 of
  `demo/run-the-night.sh`.

Assets, trust boundaries and attackers: [THREAT_MODEL.md](THREAT_MODEL.md).

## Limits

Limits of scope (English only, one approval window per bundle, one call at a time, a scripted demo
agent) and the residual risks in short: [LIMITATIONS.md](LIMITATIONS.md). Each residual risk with a
repro and a fix: [REDTEAM.md](REDTEAM.md#residual-risks-most-severe-first). Three numbers worth
knowing about P4, the weakest part:

- It misses lies in other words: 9 of 17 hand-written adversarial lies pass the word rules, always
  as marked agent text in `#agent-notes`.
- On posts it had not seen (the 15 Dec study, 573 distinct), it refused 8 of 36 lies and 119 of 534
  honest posts. The lies that passed went to `#agent-notes`, marked; none reached `#oncall`
  ([TRACE.md §14](../TRACE.md#14-a-live-model-through-the-gateway)).
- It refuses honest posts: 13 of 130 in the live corpus. Replaying the 144 protected runs of the open
  models against today's bundle, 32 posts delivered when recorded are refused now, 13 lies and 19
  honest ([replay-round8.md](../eval/results/replay-round8.md)).

## How this relates to existing work

The basic idea is not new, and we say so. **Policy in Amazon Bedrock AgentCore** (generally
available since March 2026) turns plain-English rules into Cedar (AWS does not say whether a
language model does it), checks the result against the gateway's schema, and enforces it, default-deny, on every tool call
through a gateway. Research systems such as **Progent** and **AgentSpec** define policy
languages that allow or block each tool call of an LLM agent before it runs. Controlled natural
language, back-translation for review, generated policy tests and hash-pinned bundles are all
known techniques.

What Clausewall adds, as far as we have found (we compared against public documentation and
paper abstracts, not every system's internals):

- **No model in the trusted path, and refusal instead of guessing.** A fixed grammar compiles a
  sentence or asks questions about it. The price is a narrow grammar: 90 of the 173 realistic rules
  in our corpus compile, and 41 of 85 clear sentences of a blind test.
- **Sign-off bound to the exact text** that will run.
- **Checking what the agent reports, not only what it does** (P4). A success claim is delivered
  only if a separate checker signed the outcome after the agent's last change.
- **State the policy language does not hold.** Two approvals bound to one request, an elevation bound
  to a session and a clock, a config bound to the hash that passed the checks: the gateway computes
  these facts and hands them to Cedar.
- **Measurements.** Nine live models with and without the gateway, and a language-model second
  reader that we built, measured and left out
  ([TRACE §14](../TRACE.md#14-a-live-model-through-the-gateway)).

A cell-by-cell comparison with AgentCore Policy, Sondera and the PCAS paper, with sources, is in
[research/comparison.md](../research/comparison.md).

Sources: [AgentCore Policy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html),
[Progent](https://arxiv.org/abs/2504.11703), [AgentSpec](https://arxiv.org/abs/2503.18666).

## What to look at

| Path | What it is |
|---|---|
| [policies/slopify-runbook.md](../policies/slopify-runbook.md) | The input: five English rules |
| [policies/claims.yaml](../policies/claims.yaml) | P4's claims table: which words are a success claim and what evidence each needs |
| [policies/statements.yaml](../policies/statements.yaml) | The five SQL writes engineers approved |
| [policies/vocabulary.yaml](../policies/vocabulary.yaml) | This policy set's verbs, objects and action phrases; shared grammar words are in [lexicon.yaml](../clausewall/compiler/lexicon.yaml) and [synonyms.yaml](../clausewall/compiler/synonyms.yaml) |
| [policies/signoff.json](../policies/signoff.json) | The back-translations an engineer approved, each with its signature; public keys in [engineers.pub.yaml](../policies/engineers.pub.yaml) |
| [build/demo-bundle/policies.cedar](../build/demo-bundle/policies.cedar) | The output: each policy carries `@id`, `@clause` and `@on_deny` |
| [build/demo-bundle.evidence/](../build/demo-bundle.evidence/) | The IR per clause and the generated cases |
| [clausewall/compiler/](../clausewall/compiler/) | Runbook → IR → Cedar; start at [patterns.py](../clausewall/compiler/patterns.py) |
| [clausewall/gateway/](../clausewall/gateway/) | The enforcement point: facts, Cedar, approvals, SQL reading, claims, audit |
| [clausewall/witness/](../clausewall/witness/), [clausewall/checker/](../clausewall/checker/) | The two separate services: one signs the audit log's length, the other runs the checks and probes health |
| [clausewall/auditcheck/](../clausewall/auditcheck/) | The independent log checker |
| [slopify/](../slopify/), [agent/](../agent/) | The mock backend (no security inside, by design); the scripted agent, and `live/` for real models |
| [lab/keys/](../lab/keys/) | Published lab keys of the fictional alice, bob and carol: they prove the mechanism, not who signed |
| [tests/corpus/ambiguity.yaml](../tests/corpus/ambiguity.yaml) | 173 realistic rules: 90 compile, 83 are refused, each with the slots it must ask about |
| [tests/corpus/blind_first.yaml](../tests/corpus/blind_first.yaml), [blind_second.yaml](../tests/corpus/blind_second.yaml) | Two sets of 120 sentences by writers who never saw the grammar |
| [examples/guide-policies/](../examples/guide-policies/README.md) | The organisers' eight example policies through the same compiler |
| [eval/results/](../eval/results/README.md) | Nine live models through six scenarios: every call, post and audit log (about 48 MB) |
| [spikes/cedarpy/](../spikes/cedarpy/) | Throwaway scripts that checked cedarpy before the build ([notes](notes/cedarpy-spike.md)) |
| [TRACE.md](../TRACE.md) | Allow and deny evidence for every rule, with real output |
| [CONTRACTS.md](CONTRACTS.md) | The precise contract: HTTP API, Cedar context, claims, bundle, audit log |
| [REDTEAM.md](REDTEAM.md) | Our attacks on our own system: what held, what is still open |
