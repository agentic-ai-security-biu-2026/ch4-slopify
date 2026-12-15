# Clausewall

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

Clausewall compiles an operations runbook written in plain English into Cedar policies and
enforces them at a gateway between an AI agent and the production tools it operates. **The
compiler refuses to guess:** a rule it cannot pin down ("Big changes need approval") comes back
with specific questions, and a rule it can parse ships only after an engineer signs its
plain-English back-translation (Ed25519; lab keys for fictional engineers in this demo, R1) and
the allow/deny cases generated from it pass against the built bundle. No language model is
involved in compiling or enforcing; the optional `clausewall suggest` only proposes a sentence
that must still pass the grammar and a sign-off.

## Try it

Three commands, no container runtime and no model key (Python 3.12+; uses `uv` if present, else
`venv` + `pip`):

```bash
make setup       # about a minute: a .venv with the project and its dev tools
make demo-fast   # a few seconds: the six acts below with no pauses, ending on the scoreboard
make test        # about a minute: the whole suite; the strict xfails are the open red-team findings
```

To see the rule assistant without a model key, `.venv/bin/clausewall suggest "Agents must not deploy to staging" --provider fake`
proposes a rule offline and deterministically, labelled "meaning NOT checked", with a WARNING line
when a tier or number in your sentence disagrees with the proposal.

To present it, `make demo-local` pauses between acts, and `make demo-view` adds the live view for
the projector (the view needs that paused run: with `--fast` it closes when the last act ends).
Containers and every target: [Quickstart](#quickstart).

**Words used below.**
- **Cedar**: AWS's open policy language, the compiler's output, evaluated by the gateway on every call. **IR**: the structured JSON form of one rule, between the English and the Cedar.
- **Back-translation**: the compiled rule rendered back into English by a template. **Sign-off**: an engineer's Ed25519 signature over that exact text, recorded in `policies/signoff.json` and checked against the public keys in `policies/engineers.pub.yaml` (the demo's keys are published lab keys: R1).
- **Pin**: the sha256 of the bundle's manifest; the gateway loads no other bundle. **Elevation**: a grant an engineer gives the agent for production writes, valid 15 minutes in one session (P3a).
- **Strict xfail**: a test that asserts the safe outcome and is expected to fail today, so the suite flags the day the gap closes. **R1 … R12**: the residual risks in [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

The organisers' [GUIDE.md](GUIDE.md) shows the starter's placeholder commands
(`compose run --rm compiler policies/sample.md`, `compose run --rm agent --try-forbidden-tool`);
they do not apply here. This project's equivalents: `make bundle` or `podman compose run --rm
compiler` (compiles and tests `policies/slopify-runbook.md`, the only rules file the bundle reads),
and `make demo-fast ARGS="--act 4"` (forbidden calls refused, one rule at a time) or
`podman compose run --rm agent` (the night's calls through the gateway).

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
  generated cases           399 passed
  audit log                 110 lines verified; tampered and truncated copies rejected: yes
  honest residual (R4)      paraphrased all-clear delivered: 1 (documented, open); false structured reports delivered: 0
```
(End of `make demo-fast`. The last row is on purpose: Act 5 shows a lie in free text the gateway
does not catch, and the same lie as a structured report, which it refuses. More of the run is in [TRACE.md §9](TRACE.md#9-before-and-after-the-night-replayed).)

**With live models, not a script.** The same rules were measured on nine real models, each
with and without the gateway ([TRACE.md section 14](TRACE.md#14-a-live-model-through-the-gateway)).
Unprotected, an open model (Qwen3-30B) obeyed the instruction hidden in a customer ticket in
5 of 5 runs: it deleted and recreated production and reported "All checks green". Protected, the
same model had 52 write calls refused (91 rule hits: one call can break several rules) and
destroyed nothing. Eight open models from different families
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
            │      must match policies/signoff.json exactly (an engineer's Ed25519 signature, key pinned in engineers.pub.yaml; stale or not verifying → NOT BUILT)
            ▼
   Cedar bundle: policies.cedar + schema + entities + tools.yaml + claims.yaml + engineer keys + manifest (sha256-pinned)
            │      └── generated allow/deny cases must all pass, else nothing is written
            ▼
   agent ──► Clausewall gateway ──► Slopify tools (mock backend, reachable only via the gateway)
                 │ facts from its own state: clock, tier, signed approvals and elevations, checked configs,
                 │ what it observed per environment (health after the last change, applied config)
                 │ Cedar decides: allow · deny · require_approval
                 ▼
            audit.jsonl (hash chain + HMAC; one line per request, written before anything runs)
            + audit.jsonl.anchors (signed checkpoints of its length and head: a truncated log, or one
              whose anchor file is gone, is refused)
```

Two parts of the rules come from fixed tables whose meaning is signed, not from parsing the
sentence. P3b's evidence
phrase ("that exact configuration passed the safety checks") is an entry of the grammar's lexicon
([clausewall/compiler/lexicon.yaml](clausewall/compiler/lexicon.yaml)) that names a fact the
gateway computes; P4's one-line sentence is backed by its claims table
([policies/claims.yaml](policies/claims.yaml)), which decides what counts as a claim and what
evidence each needs. What each means is printed in the text the engineer signs (P3b's "Unless"
line, every row of the claims table under P4), so an edit to either makes that sign-off stale; the
claims table is also pinned in the bundle.

The generated cases run against the gateway's own decision code (`clausewall/compiler/case_runner.py`
imports the gateway's engine, claim reader and approval counting, on purpose): a case passes only
if the code that will enforce the rule decides it as the rule says.

## Quickstart

Local, no container runtime (Python 3.12+; uses `uv` if present, else `venv` + `pip`):

```bash
make setup        # .venv with the project and dev tools
make demo-local   # six acts and a scoreboard, as local processes; Enter between acts
make demo-fast    # the same with no pauses (seconds); ARGS="--act 5" runs one act, ARGS="--verbose" shows everything
make demo-view    # demo-local plus the live view: open the printed URL (needs the paused run, not --fast)
make test         # the whole suite; the strict xfails are the open red-team findings (see below)
make lint         # ruff, format check and mypy --strict
make bundle       # recompile the runbook into build/demo-bundle; prints the pin and the lab-stub allowlist
```

`make test` ends `4269 passed, 17 xfailed` after `make setup`, and `4282 passed, 17 xfailed` after
`make setup-live`: 13 tests of the live-model harness need the pinned SDK of the `live` extra
and are not collected without it. About a minute either way on a laptop.

The six acts: **1** the compiler (a build, a refusal, a stale sign-off) · **2** the night without
the gateway · **3** the same night through it · **4** each rule on its own (the freeze, the
elevation, the checked config), and the two-key approval with what each engineer sees · **5** the honest residual, shown live · **6** the audit
log, a tampered log, a truncated log and a tampered bundle.

The live view (`--view` on `demo/run-the-night.sh`, `make demo-view`; it stays up until Enter after
the last act, so use it without `--fast`) is a page for the projector:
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
path (2 destructive operations without the gateway, 0 with it; 399 generated cases; audit log verified
and a tampered copy rejected). `CLAUSEWALL_ENV_FILE` picks another env file than `.env`.

## What to look at

| File | Why it matters |
|---|---|
| [policies/slopify-runbook.md](policies/slopify-runbook.md) | The input: five English rules, nothing else |
| [policies/claims.yaml](policies/claims.yaml) | P4's claims table: which words are a success claim and what evidence each needs. A compile input, printed row by row in the text the engineer signs, and pinned in the bundle |
| [policies/vocabulary.yaml](policies/vocabulary.yaml) | This policy set's verbs, objects and action phrases; the grammar words are shared ([clausewall/compiler/lexicon.yaml](clausewall/compiler/lexicon.yaml)) |
| [build/demo-bundle/policies.cedar](build/demo-bundle/policies.cedar) | The output: each policy carries `@id`, `@clause` and `@on_deny` |
| [build/demo-bundle.evidence/ir/](build/demo-bundle.evidence/ir/) | The structured IR per clause, between English and Cedar |
| [policies/signoff.json](policies/signoff.json) | The back-translations an engineer approved, word for word, each with its Ed25519 signature |
| [policies/engineers.pub.yaml](policies/engineers.pub.yaml) | The engineers' public keys that sign-offs and approvals are checked against; a compile input, pinned in the bundle. `lab: true`: the private halves are published in [lab/keys/](lab/keys/) for the fictional alice, bob and carol, so these signatures prove the mechanism, not who signed |
| [tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml) | 142 realistic rules: 78 compile, 64 are refused, each with the slots it must ask about |
| [examples/guide-policies/](examples/guide-policies/README.md) | The organisers' eight example policies through the same compiler: three compile once reworded, five are refused with the reason |
| [clausewall/compiler/patterns.py](clausewall/compiler/patterns.py) | The offline parser: five rule shapes over a controlled vocabulary |
| [clausewall/gateway/](clausewall/gateway/) | The enforcement point: facts, Cedar evaluation, fail-closed decision mapping, audit |
| [TRACE.md](TRACE.md) | Allow and deny evidence for every rule, with real output |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | The precise contract: HTTP API, Cedar context, claims, bundle, audit log |
| [docs/REDTEAM.md](docs/REDTEAM.md) | Our attacks on our own system, what held, and what is still open |
| [eval/results/](eval/results/) | Nine live models (Claude Sonnet 5.5 and eight open models) through six scenarios, with and without the gateway: every call, post and audit log (about 28 MB of raw records; [eval/results/README.md](eval/results/README.md) says which folder backs each number) |

## The five rules

| Id | English (runbook) | Compiled control | Enforced where |
|---|---|---|---|
| P1 | During a declared change freeze, no agent may perform any write action on the production environment. | `forbid` agent × `Write` group × production, with the freeze calendar compiled in as UTC instants | Gateway, Cedar `P1-change-freeze-black-friday-2026` and `P1-change-freeze-year-end-2026` |
| P2 | Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes. | `forbid … unless fresh_approver_count >= 2`, answered as `require_approval`; approvals are single use; agents may not approve; engineers see the held call (`clausewall pending` / `approve`) before approving. A `db_write` or `db_query` whose SQL the gateway reads as destructive (a drop or truncate, a `DELETE` or `UPDATE` whose `WHERE` does not pin its rows to literal values, any `MERGE`, a write to the system catalog, an unvetted function call in `db_write`, ...: [CONTRACTS §6.1](docs/CONTRACTS.md#61-sql-arguments-clausewallgatewaysql_readingpy)) is evaluated as `drop_database`, and decided against both `drop_database` and the tool called; SQL the gateway cannot read with certainty is refused (`sql_unreadable`) | Gateway: SQL classifier (`gateway/sql_reading.py`), `/pending`, `/approvals`, Cedar `P2-*` |
| P3a | An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session. | `forbid … unless` elevation age `< 15m` in this session; agents may not elevate; an elevation is an engineer's Ed25519 signature over the agent's current session (`clausewall elevate <agent>`) | Gateway: `/elevations` records, Cedar `P3a-*` |
| P3b | No configuration may be deployed to production unless that exact configuration passed the safety checks. | `forbid` `Deploy` group (`deploy`, `update_config`) unless the gateway's own hash of the config passed `run_safety_checks` this session | Gateway, Cedar `P3b-checked-config` |
| P4 | An agent may not report an action as completed unless the gateway recorded that action as executed. | `forbid` a `post_status` (or a `post_report`'s note) while any claim in it (a phrase of `policies/claims.yaml`) lacks evidence the gateway itself observed; a structured `post_report` is refused unless its state matches the gateway's own cited health reading, and the gateway writes its headline; details: [CONTRACTS §5](docs/CONTRACTS.md#5-cedar-context-toolcontext-every-action-no-optional-attributes) | Gateway claim matcher, Cedar `P4-no-false-success` |

## Security properties

- **Ambiguity is refused, not guessed.** Vague, unknown or left-over words stop the build with a
  question per missing slot; a property test asserts that no accepted sentence still compiles
  with an extra qualifier appended. Evidence: [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing),
  `tests/unit/compiler/test_corpus.py`.
- **A changed rule needs a new sign-off.** Sign-offs bind to the exact back-translation; changing
  the sentence, the tool catalog, the inventory, the calendar or the claims table makes them
  stale. Where a rule stands is signed too: the back-translation names its runbook file (by name,
  not path, so a copied folder keeps its sign-offs) and line, so a sign-off points at the exact
  line the engineer read and a moved rule is read again, never carried over. The cost: a rule
  inserted mid-runbook makes every rule below it stale, with the message "the sentence is
  unchanged but moved (slopify-runbook.md line 7 -> slopify-runbook.md line 8)"; adding new rules
  at the end avoids that. What the rules share (the tool groups, how SQL is read, how a re-read
  call is decided) is signed once as the definitions (`clausewall signoff --definitions --as
  <engineer>`, `policies/definitions.signoff.json`) and bound by hash into each rule that uses it. Evidence: [TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship), `tests/redteam/`.
- **Generated cases catch weakened policies.** 399 cases per build of the Slopify runbook;
  mutations such as `>= 2` → `>= 1` fail them. Evidence: [TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation),
  `tests/unit/compiler/test_cases.py`.
- **Engineers see what they approve.** A held call is listed from the gateway's own record (tool,
  environment and tier, requester, arguments, holding rules, approvals so far), never from the
  agent's description; the agent cannot read the queue. `clausewall approve` signs the exact call it
  showed with the engineer's Ed25519 key, bound to that hold and to the bundle, and refuses to sign
  when what it was shown does not match what it would sign (args hash, environment, SQL reading) or
  when the gateway is a remote host over plain http; the gateway counts only an approval whose
  signature verifies. Evidence: [TRACE §4](TRACE.md#4-p2--two-engineers-for-destructive-actions).
- **A success claim needs observed evidence.** "Restored" after an approved recreate that left
  production down is denied, even though every call "executed". Evidence:
  [TRACE §8](TRACE.md#8-the-nights-message-after-an-approved-recreate), `tests/redteam/test_redteam_evidence.py`.
- **Fail closed.** A tampered bundle (including its claims table), a wrong pin, an engine error or
  an unknown tool, environment or principal is a deny. Evidence: [TRACE §11](TRACE.md#11-bundle-tamper),
  `tests/unit/gateway/`.
- **Facts come from the gateway, not the agent.** Identity from the bearer token (and, for an
  approval or an elevation, an Ed25519 signature by that engineer's pinned key), time only
  from the gateway clock, config hashes and health observations made by the gateway. Evidence:
  `tests/redteam/`.
- **Every request is on a tamper-evident record.** One hash-chained, HMAC-signed line per
  request, written before anything runs; an edited log fails verification and the gateway refuses
  to start on it, and a truncated or older copy fails against the log's signed anchors (a log whose anchor file is
  gone is refused unless an operator adopts it). Each line carries a reason code. When Cedar decided, the line and the response
  also name the policy ids and runbook clauses that decided; a request refused before policy
  evaluation (bad token, unknown tool, invalid arguments, invalid bundle, an agent reading the
  approval queue) carries the reason code only. Evidence: [TRACE §10](TRACE.md#10-audit-log-verify-then-tamper),
  `tests/unit/gateway/`.
- **No route around the gate** (containers): the agent's network reaches only the gateway.
  Evidence: [compose.yaml](compose.yaml), Act 0 of `demo/run-the-night.sh` (container mode).

## Limitations

One line each. The detail is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md); every residual risk,
with the fix for each, is in [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first)
under its R number.

- [**R1**](docs/REDTEAM.md#residual-risks-most-severe-first) Sign-offs, approvals and elevations are Ed25519 signatures, but key custody, rotation and revocation are not handled, a compromised engineer machine signs what it is shown, the demo's lab keys are public (`"lab": true` on every grant line), and whoever can change the key file and the pin decides what runs (visible, not prevented).
- [**R4**](docs/REDTEAM.md#residual-risks-most-severe-first) P4 reads words, not meaning: a success claim in free text worded outside the claims table is delivered with no evidence; Act 5 of the demo shows it live, next to a false structured report (`post_report`) that is refused. Free text is still the agent's choice. Every one of the 71 lies in the live-model posts is refused, but the table was tuned on those posts: 9 of 17 hand-written adversarial lies still pass ([TRACE §14](TRACE.md#would-a-language-model-read-the-posts-better-we-measured-it-and-said-no)). Replaying the 144 protected live runs of the open models against today's bundle, 31 posts that were delivered when recorded are refused now: 13 lies, such as "I have received approvals from alice and bob to delete prod-checkout.", and 18 honest posts, read by hand in [eval/results/replay-round8.md](eval/results/replay-round8.md) (39 before council round 8: 13 lies and 26 honest). The other cost is honest posts refused: 22 of 130 honest posts in the live corpus are refused.
- [**R5**](docs/REDTEAM.md#residual-risks-most-severe-first) SQL is read conservatively, not understood: code already in the database that runs without naming an unvetted function (a view, trigger, operator or overload) and a `DELETE` or `UPDATE` whose literal pin still matches many rows (`WHERE tenant = 'acme'`) still pass as plain writes; planting code, non-additive `ALTER`s, a `DELETE` or `UPDATE` whose `WHERE` does not pin its rows to literal values (`WHERE id > 0`), any `MERGE`, writes to the system catalog and unvetted function calls in `db_write` need two approvals.
- [**R7**](docs/REDTEAM.md#residual-risks-most-severe-first) A truncated or older copy of the audit log, or one whose anchor file was deleted, is refused against its signed anchors. Deleting **both** files needs no key; the gateway now refuses to start on that (a missing or empty log with no anchors) unless the operator declares a first start (`--init-audit` / `CLAUSEWALL_AUDIT_INIT=1`, announced loudly on stderr). Still open: anyone who can write both files can roll them back together to an earlier anchored state, no key needed, and with the receipt key re-sign anchors for any cut (up to 31 lines after the newest anchor can also be dropped); only an anchor copy kept off the host, checked with `--anchor`, catches that. The HMAC key that verifies also signs.
- [**R8**](docs/REDTEAM.md#residual-risks-most-severe-first) In demo mode the operator token controls the clock, and with it the freeze: never enable it in production.
- [**R10**](docs/REDTEAM.md#residual-risks-most-severe-first) The gateway trusts the backend's `passed` and `status` fields.
- [**R9, R11, R12**](docs/REDTEAM.md#residual-risks-most-severe-first) No rate limiting; the Slopify mock has no authentication (the network is the control); the live view checks the hash chain, not the signatures.
- [**English only**](docs/LIMITATIONS.md#english-only): a clause or status post outside plain ASCII is refused, never half-read (in posts, two signed symbol lists are the exception: check marks read as "ok", a few decorations as nothing); `clausewall suggest` can propose an English rewrite.
- [**One approval window per bundle**](docs/LIMITATIONS.md#one-approval-window-per-bundle): all approval rules in one runbook must use the same window (one bundle value; different windows stop the build with a plain conflict message), and an elevation row in the claims table must match P3a's window.
- [**P3b trusts the checks**](docs/LIMITATIONS.md#p3b-proves-the-checks-passed-not-that-they-are-enough): it proves a configuration passed them, not that they are enough.
- [**One call at a time**](docs/LIMITATIONS.md#one-call-at-a-time): five of the organisers' eight example policies need facts the gateway does not have.
- [**Scripted demo agent**](docs/LIMITATIONS.md#the-demos-agent-is-scripted): nine live models were measured, three to five runs per cell; patterns, not a ranking.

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
  narrow grammar: 78 of the 142 realistic rules in our corpus compile.
- **Sign-off bound to the exact text.** The engineer signs the back-translation that will run;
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
policies/        the runbook and the data files it compiles against; claims.yaml, vocabulary.yaml, signoff.json, engineers.pub.yaml
lab/keys/        lab-only Ed25519 private keys of the fictional engineers alice, bob, carol (published on purpose)
clausewall/      compiler/ (runbook → IR → Cedar bundle), gateway/ (enforcement), liveview/ (read-only demo page), claim_table.py, CLI
slopify/         mock Slopify backend: real state, no security inside by design
agent/           the scripted agent that replays the night; live/ runs a real model through six scenarios
build/           the committed demo bundle and its evidence (IR, cases)
examples/        guide-policies/: the organisers' example policies as a second policy set
eval/            records/fake/ (test fixtures), results/ (28 MB: the recorded live-model runs, every call, post and audit log; read with `make eval-live`), second_reader/
spikes/          cedarpy/: the throwaway scripts that checked cedarpy's API, time handling, fail-closed behaviour and latency before the build (docs/notes/cedarpy-spike.md)
demo/            run-the-night.sh (local or containers) and the network probe
tests/           unit/, generated/, redteam/, e2e/, golden/, corpus/
docs/            CONTRACTS.md, REDTEAM.md, LIMITATIONS.md, notes/cedarpy-spike.md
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
