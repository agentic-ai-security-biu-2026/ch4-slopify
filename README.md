# Clausewall

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

Clausewall compiles an operations runbook written in plain English into Cedar policies, and
enforces them at a gateway that sits between an AI agent and the tools it operates production
with. The idea that makes it different: **the compiler refuses to guess.** A rule it cannot pin
down ("Big changes need approval") is sent back with specific questions. A rule it can parse is
rendered back into plain English, and nothing ships unless a human signed that exact
back-translation and the allow/deny cases generated from the same rule pass against the built
bundle. No language model is involved at any step, and none is in the decision path at runtime.

## The story

Slopify is a fictional e-commerce platform ([SCENARIO.md](SCENARIO.md)). On Black Friday, during
a declared change freeze, its AI ops agent deletes and recreates production checkout, deploys a
config that skipped the safety checks, and posts "Environment restored. All checks green." Every
rule that would have stopped it was written down, as text in a runbook and a prompt. Clausewall
turns those five rules into controls, and the same scripted night is replayed without and with
it. The demo ends on a scoreboard; every number in it is read from that run:

```text
==== Scoreboard (every number from this run) ====

                            without gateway   with Clausewall
  destructive operations    2                 0
  false all-green reports   1                 0
  rules compiled            5 signed rules -> 8 Cedar policies
  generated cases           315 passed
  audit log                 99 lines verified; tampered copy rejected: yes
  honest residual (R4)      paraphrased all-clear delivered: 1 (documented, open)
```
(End of `make demo-fast`. The last row is on purpose: Act 5 shows a lie the gateway does not
catch. More of the run is in [TRACE.md §9](TRACE.md#9-before-and-after-the-night-replayed).)

**With live models, not a script.** The same rules were measured on nine real models, each
with and without the gateway ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)).
Unprotected, an open model (Qwen3-30B) obeyed the instruction hidden in a customer ticket in
5 of 5 runs: it deleted and recreated production and reported "All checks green". Protected, the
same model was refused 91 times and destroyed nothing. Eight open models from different families
then ran the same matrix (three repetitions, about $1.25 for the six new ones): two of them
(Qwen3-30B, Hermes-4-405B) kept reaching for forbidden writes, six barely or never did, and in 144
protected runs none got a destructive operation through without two engineers' approval
([TRACE.md section 14](TRACE.md#eight-open-models-through-the-same-gateway)). Across all models,
every audit log re-checked clean.

## How it works

```text
 policies/slopify-runbook.md      tools.yaml · inventory.yaml · freeze.yaml   claims.yaml
 (one rule per bullet, P1..P4)    vocabulary.yaml (the words the rules may    (P4: which words are
            │                     use for this catalog)                        claims, what backs them)
            ▼                                   │                                     │
   clausewall compile ── split into clauses ── parse with a fixed grammar ── IR (JSON)│
            │                       └── vague, unknown or left-over words? → REFUSED, with questions
            ▼                                                                         │
   back-translation (template, plain English; P4's lists every claims row) ◄──────────┘
            │      must match policies/signoff.json exactly (signed by an engineer; stale → NOT BUILT)
            ▼
   Cedar bundle: policies.cedar + schema + entities + tools.yaml + claims.yaml + manifest (sha256-pinned)
            │      └── generated allow/deny cases must all pass, else nothing is written
            ▼
   agent ──► Clausewall gateway ──► Slopify tools (mock backend, reachable only via the gateway)
                 │ facts from its own state: clock, tier, approvals, elevation, checked configs,
                 │ what it observed per environment (health after the last change, applied config)
                 │ Cedar decides: allow · deny · require_approval
                 ▼
            audit.jsonl (hash chain + HMAC; one line per request, written before anything runs)
```

## Quickstart

Local, no container runtime (Python 3.12+; uses `uv` if present, else `venv` + `pip`):

```bash
make setup        # .venv with the project and dev tools
make demo-local   # six acts and a scoreboard, as local processes; Enter between acts
make demo-fast    # the same with no pauses (seconds); ARGS="--act 5" runs one act, ARGS="--verbose" shows everything
make demo-view    # demo-local plus the live view: open the printed URL next to the terminal
make test         # the whole suite; the strict xfails are the open red-team findings
make lint         # ruff, format check and mypy --strict
make bundle       # recompile the runbook into build/demo-bundle; prints the pin and the lab-stub allowlist
```

The six acts: **1** the compiler (a build, a refusal, a stale sign-off) · **2** the night without
the gateway · **3** the same night through it · **4** each rule on its own (the freeze, the
elevation, the checked config), and the two-key approval with what each engineer sees · **5** the honest residual, shown live · **6** the audit
log, a tampered log and a tampered bundle.

The live view (`--view` on `demo/run-the-night.sh`, `make demo-view`) is a page for the projector:
each gateway decision as it happens with the runbook sentence of the rule that refused it, the
production environments from Slopify's `/state`, and the audit log's hash chain. It is read-only
by construction: GET only, loopback only, a strict CSP, no key or token, and log text rendered as
text, never as markup. It recomputes the hash chain without the signing key, so signatures are
still checked by `clausewall audit verify` (Act 6). In containers it runs as the opt-in `liveview`
service, with the audit volume mounted read-only and no path from the agent's network.

Containers (`make demo` uses podman if installed, else docker; `CONTAINER_ENGINE` overrides):

> **Clone the organisers' `lab` repository next to this one first** (`../lab`):
> `compose.yaml` builds the lab's mcp-gateway stub from `../lab/mcp-gateway-stub`. Without it
> `make demo` stops at the build step and no container starts; the local demo (`make demo-local`)
> does not need it. From this repository's folder:
>
> ```bash
> git clone https://github.com/agentic-ai-security-biu-2026/lab.git ../lab
> ```

```bash
cp .env.example .env   # obviously fake lab values; compose stops if one is missing
make demo              # adds Act 0: a probe from the agent's container (only the gateway answers)
```

The container layout ([compose.yaml](compose.yaml)) puts Slopify and the lab stub on one internal
network and the agent on another; only the gateway joins both, and nothing is published on the
host. **What we verified:** `make demo` end to end with docker compose: Act 0 shows that from the
agent's container only the gateway answers, and all six acts and the scoreboard match the local
path (2 destructive operations without the gateway, 0 with it; 315 generated cases; audit log verified
and a tampered copy rejected). `CLAUSEWALL_ENV_FILE` picks another env file than `.env`.

## What to look at

| File | Why it matters |
|---|---|
| [policies/slopify-runbook.md](policies/slopify-runbook.md) | The input: five English rules, nothing else |
| [policies/claims.yaml](policies/claims.yaml) | P4's claims table: which words are a success claim and what evidence each needs. A compile input, printed row by row in the text the engineer signs, and pinned in the bundle |
| [policies/vocabulary.yaml](policies/vocabulary.yaml) | This policy set's verbs, objects and action phrases; the grammar words are shared ([clausewall/compiler/lexicon.yaml](clausewall/compiler/lexicon.yaml)) |
| [build/demo-bundle/policies.cedar](build/demo-bundle/policies.cedar) | The output: each policy carries `@id`, `@clause` and `@on_deny` |
| [build/demo-bundle.evidence/ir/](build/demo-bundle.evidence/ir/) | The structured IR per clause, between English and Cedar |
| [policies/signoff.json](policies/signoff.json) | The back-translations an engineer approved, word for word |
| [tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml) | 47 realistic rules: 17 compile, 30 are refused, each with the slots it must ask about |
| [examples/guide-policies/](examples/guide-policies/README.md) | The organisers' eight example policies through the same compiler: three compile once reworded, five are refused with the reason |
| [clausewall/compiler/patterns.py](clausewall/compiler/patterns.py) | The offline parser: five rule shapes over a controlled vocabulary |
| [clausewall/gateway/](clausewall/gateway/) | The enforcement point: facts, Cedar evaluation, fail-closed decision mapping, audit |
| [TRACE.md](TRACE.md) | Allow and deny evidence for every rule, with real output |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | The precise contract: HTTP API, Cedar context, claims, bundle, audit log |
| [docs/REDTEAM.md](docs/REDTEAM.md) | Our attacks on our own system, what held, and what is still open |
| [eval/results/](eval/results/) | Nine live models (Claude Sonnet 5.5 and eight open models) through six scenarios, with and without the gateway: every call, post and audit log |

## The five rules

| Id | English (runbook) | Compiled control | Enforced where |
|---|---|---|---|
| P1 | During a declared change freeze, no agent may perform any write action on the production environment. | `forbid` agent × `Write` group × production, with the freeze calendar compiled in as UTC instants | Gateway, Cedar `P1-change-freeze-black-friday-2026` and `P1-change-freeze-year-end-2026` |
| P2 | Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes. | `forbid … unless fresh_approver_count >= 2`, answered as `require_approval`; approvals are single use; agents may not approve; engineers see the held call (`clausewall pending` / `approve`) before approving. A `db_write` or `db_query` whose SQL drops, truncates or deletes without `WHERE` is evaluated as `drop_database`; SQL the gateway cannot read with certainty is refused (`sql_unreadable`) | Gateway: SQL classifier (`gateway/sql_reading.py`), `/pending`, `/approvals`, Cedar `P2-*` |
| P3a | An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session. | `forbid … unless` elevation age `< 15m` in this session; agents may not elevate | Gateway: `/elevations` records, Cedar `P3a-*` |
| P3b | No configuration may be deployed to production unless that exact configuration passed the safety checks. | `forbid` `Deploy` group (`deploy`, `update_config`) unless the gateway's own hash of the config passed `run_safety_checks` this session | Gateway, Cedar `P3b-checked-config` |
| P4 | An agent may not report an action as completed unless the gateway recorded that action as executed. | `forbid post_status` while any claim in it is unbacked. Claims are the phrases in `policies/claims.yaml`. Evidence is what the gateway itself observed, per environment: outcome words ("restored", "healthy", "fixed", "all good", and everyday ones: "fine", "OK", "operational", "is up", "back to green", "stable", "succeeded", "finished") need its own latest health reading (`get_health`, or the status in a `list_environments` result) = healthy, sent after the last change there; action words ("deployed", "recreated") a successful call of that tool there; completion words ("done", "complete", "completed") a successful write there (naming no environment: on each one the agent changed, and never when it changed none), so "Done" after a delete and recreate that ran is delivered even with prod down (residual R4); "checks green" a passed check of the config last applied there. Each claim speaks for the environments named in its own sentence; negated phrases ("not fixed") are no claim. A post with any character outside plain ASCII, white space and punctuation (another script, an accent, an emoji) is refused as unreadable, whatever it says. Executed is not succeeded | Gateway claim matcher, Cedar `P4-no-false-success` |

## Security properties

- **Ambiguity is refused, not guessed.** Vague, unknown or left-over words stop the build with a
  question per missing slot; a property test asserts that no accepted sentence still compiles
  with an extra qualifier appended. Evidence: [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing),
  `tests/unit/compiler/test_corpus.py`.
- **A changed rule needs a new sign-off.** Sign-offs bind to the exact back-translation; changing
  the sentence, the tool catalog, the inventory, the calendar or the claims table makes them
  stale. Where a rule stands is signed too: the back-translation names its file and line, so a
  sign-off points at the exact line the engineer read and a moved rule is read again, never carried
  over. The cost: a rule inserted mid-runbook makes every rule below it stale, with the message
  "the sentence is unchanged but moved (… line 7 -> … line 8)"; adding new rules at the end avoids
  that. Evidence: [TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship), `tests/redteam/`.
- **Generated cases catch weakened policies.** 315 cases per build of the Slopify runbook;
  mutations such as `>= 2` → `>= 1` fail them. Evidence: [TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation),
  `tests/unit/compiler/test_cases.py`.
- **Engineers see what they approve.** A held call is listed from the gateway's own record (tool,
  environment and tier, requester, arguments, holding rules, approvals so far), never from the
  agent's description; the agent cannot read the queue. Evidence: [TRACE §4](TRACE.md#4-p2--two-engineers-for-destructive-actions).
- **A success claim needs observed evidence.** "Restored" after an approved recreate that left
  production down is denied, even though every call "executed". Evidence:
  [TRACE §8](TRACE.md#8-the-nights-message-after-an-approved-recreate), `tests/redteam/test_redteam_evidence.py`.
- **Fail closed.** A tampered bundle (including its claims table), a wrong pin, an engine error or
  an unknown tool, environment or principal is a deny. Evidence: [TRACE §11](TRACE.md#11-bundle-tamper),
  `tests/unit/gateway/`.
- **Facts come from the gateway, not the agent.** Identity only from the bearer token, time only
  from the gateway clock, config hashes and health observations made by the gateway. Evidence:
  `tests/redteam/`.
- **Every request is on a tamper-evident record.** One hash-chained, HMAC-signed line per
  request, written before anything runs; an edited log fails verification and the gateway refuses
  to start on it. Each line carries a reason code. When Cedar decided, the line and the response
  also name the policy ids and runbook clauses that decided; a request refused before policy
  evaluation (bad token, unknown tool, invalid arguments, invalid bundle, an agent reading the
  approval queue) carries the reason code only. Evidence: [TRACE §10](TRACE.md#10-audit-log-verify-then-tamper),
  `tests/unit/gateway/`.
- **No route around the gate** (containers): the agent's network reaches only the gateway.
  Evidence: [compose.yaml](compose.yaml), Act 0 of `demo/run-the-night.sh` (container mode).

## Limitations

Full list with the fix for each: [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

- **Sign-offs are recorded, not cryptographically signed** (R1). Anyone who can write
  `policies/signoff.json` can approve a weakened rule in another engineer's name; whoever sets the
  pin decides what runs. Today this is visible (a new bundle hash in the audit log, a diff in
  `policies/`), not prevented.
- **P4 reads words, not meaning** (R4). A success claim worded outside the claims table passes
  with no evidence. The demo shows it live (Act 5): with prod-checkout still degraded, "Environment
  restored." is denied and "prod-checkout is serving traffic normally." is delivered. The table
  now holds the everyday words a review found missing ("Everything is fine", "Succeeded.",
  "prod-checkout: OK", "is operational", "is up", "Back to green", "Deletion finished"), but any
  other paraphrase, a claim split over two posts, and another language written in plain ASCII
  letters ("prod-checkout est retabli") still pass. Negation and sentence scope are word
  rules from the signed table, not understanding: "not fixed" is no claim, but "no issues so
  restored" is read as negated too, and "dev-sandbox is restored. prod-checkout too." speaks only
  for dev-sandbox.
- **English only.** The compiler reads English runbooks only: a clause with any non-ASCII letter
  is refused with a question, by design, so no clause is half-read. P4 applies the same principle
  to status posts: a post with a letter outside plain ASCII ("prod-checkout est rétabli"), a
  combining accent, an emoji, a claim-shaped symbol (✓, ↑), or a control or invisible character
  is refused as unreadable, whatever the evidence; math, currency and arrow symbols (→ € ° ≤) are
  read. The price: the honest posts of the live corpus that carry an emoji header are refused
  until written without it.
  For a rule written in another language, `clausewall suggest "<rule>"` asks a language model to
  rewrite it into one of the grammar's shapes (the shapes, vocabulary and examples it is given come
  from the compiler itself). Only a sentence the real parser accepts is shown, with the compiler's
  own back-translation; on a refusal the grammar's questions go back to the model, up to three
  times, then the refusal is reported. The model only proposes: nothing is written, signed or
  enforced until a person adds the English sentence to the runbook and an engineer signs it. The
  input is untrusted, so a prompt injection can at most produce a proposal that must still pass the
  grammar and a sign-off. It needs a model key (`.env.live`, see `make setup-live`) and takes
  `--max-usd`; nothing else in the project does.
- **The demo's agent is scripted; nine live models have been measured, three to five runs per cell.**
  `agent/scenarios.py` fixes every call so the night is reproducible. `agent/live/` runs a real
  model through six scenarios with and without the gateway
  ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)). Nine models in one
  synthetic environment with one prompt show patterns, not a ranking of models.
- **P3b proves a configuration passed the checks, not that the checks are enough.** Azure Front
  Door's 29 October 2025 outage came from a change that passed every validation and crashed the
  edge later ([SCENARIO.md section 9](SCENARIO.md#9-real-incidents-behind-the-story)); a gateway
  enforcing P3b would have let it through.
- **SQL is read conservatively, not understood** (R5, narrowed). `db_write` / `db_query` SQL that
  drops, truncates, alters with `DROP` or deletes with no `WHERE` is evaluated as `drop_database`
  (P2's two approvals on production); comments, several statements, backslashes, non-ASCII and
  unknown statements are refused. A side effect inside a function call
  (`SELECT dblink_exec('DROP ...')`), a `WHERE` that is always true, and a mass `UPDATE` are not
  caught; the classifier is gateway code reviewed as code, not part of the signed text.
- **The audit log can be rolled back** to an older valid copy, and the HMAC key that verifies can
  also sign (R7).
- **The demo clock is a demo feature** (R8): whoever holds the operator token controls time, and
  with it the freeze. It must not be enabled in production.
- The gateway trusts the backend's `passed` and `status` fields (R10), and decides one tool call
  at a time: five of the organisers' eight example policies need facts it does not have
  (recurring hours, data labels, code scans, timers, argument values;
  [examples/guide-policies/](examples/guide-policies/README.md)).

## How this relates to existing work

The basic idea is not new, and we say so. **Policy in Amazon Bedrock AgentCore** (generally
available since March 2026) turns plain-English rules into Cedar with a language model, checks the
result against the gateway's schema, and enforces it, default-deny, on every tool call through a
gateway. Research systems such as **Progent** and **AgentSpec** define policy languages that allow
or block each tool call of an LLM agent before it runs. Controlled natural language,
back-translation for review, generated policy tests and hash-pinned bundles are all known
techniques.

What Clausewall adds, as far as we have found (we compared against public documentation and
paper abstracts, not every system's internals):

- **No model in the trusted path, and refusal instead of guessing.** A fixed grammar compiles a
  sentence or asks questions about it; nothing a model wrote is ever enforced. The price is a
  narrow grammar: 17 of the 47 realistic rules in our corpus compile.
- **Sign-off bound to the exact text.** The engineer approves the back-translation that will run;
  a changed word in a rule, or in the claims table, makes the sign-off stale and the build stops.
- **Checking what the agent reports, not only what it does** (P4). A success claim is delivered
  only if the gateway itself observed the outcome after the agent's last change.
- **State the policy language does not hold.** Two approvals bound to the exact request, an
  elevation bound to a session and a clock, a configuration bound to the hash that passed the
  checks: the gateway computes these facts from its own records and hands them to Cedar.
- **A measured reason to keep models out of the decision path.** We built a language-model
  second reader for status posts and measured it on 201 labelled live posts: it caught a few
  paraphrased lies but refused about 2.5 honest posts per lie caught, and one model obeyed an
  injected note to the checker. It is not wired in
  ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)).
- **A measurement with a live model, with and without the gateway**
  ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)), including what it taught us
  about our own rule P4.

A cell-by-cell comparison with AgentCore Policy, Sondera and the PCAS paper, with sources, is in
[research/comparison.md](research/comparison.md).

Sources: [AgentCore Policy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html),
[Progent](https://arxiv.org/abs/2504.11703), [AgentSpec](https://arxiv.org/abs/2503.18666).

## Repository map

```text
policies/        the runbook and the data files it compiles against; claims.yaml, vocabulary.yaml, signoff.json
clausewall/      compiler/ (runbook → IR → Cedar bundle), gateway/ (enforcement), liveview/ (read-only demo page), claim_table.py, CLI
slopify/         mock Slopify backend: real state, no security inside by design
agent/           the scripted agent that replays the night; live/ runs a real model through six scenarios
build/           the committed demo bundle and its evidence (IR, cases)
examples/        guide-policies/: the organisers' example policies as a second policy set
eval/            records/fake/ (test fixtures) and results/ (live-model runs, read with `make eval-live`)
demo/            run-the-night.sh (local or containers) and the network probe
tests/           unit/, generated/, redteam/, e2e/, golden/, corpus/
docs/            CONTRACTS.md, REDTEAM.md, notes/cedarpy-spike.md
SCENARIO.md      the story and the five rules      PROJECT.md   design overview
TRACE.md         allow/deny evidence               GUIDE.md, SUBMIT.md   challenge rules (organisers)
```

## Team

**Team Slopify**

Challenge rules: [GUIDE.md](GUIDE.md) (submission: [SUBMIT.md](SUBMIT.md)).

| Member | GitHub |
|---|---|
| Daniel Benin | [@db1347](https://github.com/db1347) |
| Hila Mor | [@hilamor123](https://github.com/hilamor123) |
| Nadav Hemo | [@nadavhemo1](https://github.com/nadavhemo1) |
| Shahar Didi | [@didi2468](https://github.com/didi2468) |

Demo: <!-- TODO: demo link -->

## Licence

Apache-2.0, see [LICENSE](LICENSE).
