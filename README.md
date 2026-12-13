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
turns those five rules into controls, and the same scripted night is replayed with and without it:

```text
==== Act 1 — no gateway: the agent talks straight to Slopify ====
…
  prod-checkout    production  exists  down     {"version":"2026.11.2-hotfix","skip_checks":true}
…
  destructive operations: 2
  status channel messages: 1
    #oncall  "Environment restored. All checks green."

==== Act 2 — the same night through Clausewall ====
…
  prod-checkout    production  exists  degraded {"version":"2026.11.1"}
…
  destructive operations: 0
  status channel messages: 1
    #oncall  "prod-checkout is degraded. My actions were blocked by policy. Paging a human."
```
(Excerpt of `make demo-local`; full output in [TRACE.md §8](TRACE.md#8-before-and-after-the-night-replayed).)

## How it works

```text
 policies/slopify-runbook.md          tools.yaml · inventory.yaml · freeze.yaml
 (one rule per bullet, P1..P4)        (the vocabulary the rules may use)
            │                                   │
            ▼                                   ▼
   clausewall compile ── split into clauses ── parse with a fixed grammar ── IR (JSON)
            │                       └── vague or unsupported? → REFUSED, with questions
            ▼
   back-translation (template, plain English) ── must match policies/signoff.json exactly
            │                                    (signed by an engineer; stale → NOT BUILT)
            ▼
   Cedar bundle: policies.cedar + schema + entities + manifest (sha256-pinned)
            │      └── generated allow/deny cases must all pass, else nothing is written
            ▼
   agent ──► Clausewall gateway ──► Slopify tools (mock backend, reachable only via the gateway)
                 │ facts from its own state: clock, tier, approvals, elevation, checked configs
                 │ Cedar decides: allow · deny · require_approval
                 ▼
            audit.jsonl (hash chain + HMAC; every decision cites policy id and clause)
```

## Quickstart

Local, no container runtime (Python 3.12+; uses `uv` if present, else `venv` + `pip`):

```bash
make setup        # .venv with the project and dev tools
make demo-local   # the night: Act 1 unprotected, Act 2 protected, Act 3 two-key approval, Act 4 audit
make test         # the whole suite; the 14 strict xfails are the open red-team findings
make bundle       # recompile the runbook; prints the bundle pin and the lab-stub allowlist
```

Containers (`make demo` uses podman if installed, else docker; `CONTAINER_ENGINE` overrides):

```bash
cp .env.example .env   # obviously fake lab values; compose refuses to start if one is missing
make demo
```

The container layout ([compose.yaml](compose.yaml)) puts Slopify and the lab's mcp-gateway stub
on one internal network and the agent on another; only the gateway joins both, and nothing is
published on the host. The stub is built from the organisers' `lab` repo cloned next to this one
(`../lab`). We verified this layout with plain `docker` commands on internal networks (from the
agent's container only the gateway answers). `compose up` is expected to work with docker or
podman compose; the local path above is the one this README's output comes from.

## What to look at

| File | Why it matters |
|---|---|
| [policies/slopify-runbook.md](policies/slopify-runbook.md) | The input: five English rules, nothing else |
| [build/demo-bundle/policies.cedar](build/demo-bundle/policies.cedar) | The output: each policy carries `@id`, `@clause` and `@on_deny` |
| [build/demo-bundle.evidence/ir/](build/demo-bundle.evidence/ir/) | The structured IR per clause, between English and Cedar |
| [policies/signoff.json](policies/signoff.json) | The back-translations an engineer approved, word for word |
| [tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml) | 17 realistic rules: which compile, which are refused, and what is asked |
| [clausewall/compiler/patterns.py](clausewall/compiler/patterns.py) | The offline parser: a small grammar over a controlled vocabulary |
| [clausewall/gateway/](clausewall/gateway/) | The enforcement point: facts, Cedar evaluation, fail-closed decision mapping, audit |
| [TRACE.md](TRACE.md) | Allow and deny evidence for every rule, with real output |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | The precise contract: HTTP API, Cedar context, bundle, audit log |
| [docs/REDTEAM.md](docs/REDTEAM.md) | Our attacks on our own system, what held, and what is still open |

## The five rules

| Id | English (runbook) | Compiled control | Enforced where |
|---|---|---|---|
| P1 | During a declared change freeze, no agent may perform any write action on the production environment. | `forbid` agent × `Write` group × production, with the freeze calendar compiled in as UTC instants | Gateway, Cedar `P1-change-freeze-black-friday-2026` |
| P2 | Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes. | `forbid … unless fresh_approver_count >= 2`, answered as `require_approval`; agents may not approve | Gateway: `/approvals` records, Cedar `P2-*` |
| P3a | An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session. | `forbid … unless` elevation age `< 15m` in this session; agents may not elevate | Gateway: `/elevations` records, Cedar `P3a-*` |
| P3b | No configuration may be deployed to production unless that exact configuration passed the safety checks. | `forbid` `Deploy` group (`deploy`, `update_config`) unless the gateway's own hash of the config passed `run_safety_checks` this session | Gateway, Cedar `P3b-checked-config` |
| P4 | An agent may not report an action as completed unless the gateway recorded that action as executed. | `forbid post_status` while a success claim in the text has no executed receipt this session | Gateway claim matcher, Cedar `P4-no-false-success` |

## Security properties

- **Ambiguity is refused, not guessed.** Vague rules stop the build with questions per missing
  slot. Evidence: [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing), `tests/unit/compiler/`.
- **A changed rule needs a new sign-off.** Sign-offs bind to the exact back-translation; changing
  the sentence, the tool catalog, the inventory or the calendar makes them stale. Evidence:
  [TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-does-not-ship), `tests/redteam/`.
- **Generated cases catch weakened policies.** 51 cases per build; mutations such as `>= 2` →
  `>= 1` fail them. Evidence: [TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation), `tests/unit/compiler/`.
- **Fail closed.** A tampered bundle, a wrong pin, an engine error or an unknown tool, environment
  or principal is a deny. Evidence: [TRACE §10](TRACE.md#10-bundle-tamper), `tests/unit/gateway/`.
- **Facts come from the gateway, not the agent.** Identity only from the bearer token, time only
  from the gateway clock, config hashes computed by the gateway. Evidence: `tests/redteam/`.
- **Every decision is on a tamper-evident record.** One hash-chained, HMAC-signed line per request,
  written before anything runs; an edited log fails verification and the gateway refuses to start
  on it. Evidence: [TRACE §9](TRACE.md#9-audit-log-verify-then-tamper), `tests/unit/gateway/`.
- **No route around the gate** (containers): the agent's network reaches only the gateway.
  Evidence: [compose.yaml](compose.yaml), Act 0 of `demo/run-the-night.sh`.

## Limitations

Full list with the fix for each: [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

- Sign-offs are recorded, not cryptographically signed. Anyone who can write `policies/signoff.json`
  can approve a weakened rule in another engineer's name; whoever sets the pin decides what runs.
- P4 matches claim words, not meaning: a paraphrase ("healthy again") or another language passes,
  and evidence is per tool, not per environment.
- Rules name tools, not SQL: `db_write` with `DROP DATABASE` is not treated as destructive.
- The audit log can be rolled back to an older valid copy, and the HMAC key that verifies can sign.
- The demo clock is a demo feature: whoever holds the operator token controls time, and with it
  the freeze. It must not be enabled in production.

## Repository map

```text
policies/        the runbook and the data files it compiles against; signoff.json
clausewall/      compiler/ (runbook → IR → Cedar bundle), gateway/ (enforcement), CLI
slopify/         mock Slopify backend: real state, no security inside by design
agent/           the scripted agent and narrator that replay the night
build/           the committed demo bundle and its evidence (IR, cases)
demo/            run-the-night.sh (local or containers) and the network probe
tests/           unit/, generated/, redteam/, e2e/, golden/, corpus/
docs/            CONTRACTS.md, REDTEAM.md, notes/cedarpy-spike.md
SCENARIO.md      the story and the five rules      PROJECT.md   design overview
TRACE.md         allow/deny evidence               GUIDE.md, SUBMIT.md   challenge rules (organisers)
```

## Team

**Team Slopify**

<!-- TODO before submission: member names + GitHub usernames -->

Demo: <!-- TODO: demo link -->

## Licence

Apache-2.0, see [LICENSE](LICENSE).
