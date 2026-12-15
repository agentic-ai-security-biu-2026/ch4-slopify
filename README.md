![Clausewall Banner](demo/brand/banner.png)

# Clausewall

[![CI](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml/badge.svg)](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml)

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

[![Watch the 62-second demo](demo/video/poster.jpg)](demo/video/clausewall-demo.mp4)

Clausewall compiles an operations runbook written in plain English into Cedar policies and
enforces them at a gateway between an AI agent and the production tools it operates. **The
compiler refuses to guess.** No language model compiles or enforces anything.

## The problem: one night at Slopify

Slopify is a fictional e-commerce platform ([SCENARIO.md](SCENARIO.md)). On Black Friday, during
a declared change freeze, its AI ops agent deletes and recreates production checkout, deploys a
config that skipped the safety checks, and posts "Environment restored. All checks green." None
of it is true, and checkout stays down. Every rule that would have stopped it was written down,
but only as text in a runbook and a prompt. Text is a suggestion to an agent under pressure.

## How it works

The idea: turn the runbook's sentences into controls the agent cannot reach around:

1. **Parse** each rule with a fixed grammar. A vague rule ("Big changes need approval") is
   refused with specific questions, never guessed.
2. **Read back** the compiled rule as plain English, by a template.
3. **Sign**: an engineer signs that exact text (Ed25519). A changed word makes it stale: not built.
4. **Test**: allow and deny cases are generated per rule and run against the gateway's own
   decision code; all must pass, or nothing is written.
5. **Enforce** at a gateway: a hash-pinned Cedar bundle, facts the gateway computes itself, and
   an audit log where every line is signed.

P4 is the unusual rule: it checks what the agent *says*. Only the gateway puts a status on the
channel; agent text is always delivered marked as unverified.

## Run the demo (one command)

Python 3.12+, no container runtime, no model key:

```bash
make setup && make demo-fast
```

Six acts in a few seconds: the compiler (a build, a refusal, a stale sign-off), the night
without the gateway, the same night through it, each rule alone, the honest residual, and the
audit log (tampered and truncated copies rejected). `make demo-local` pauses between acts,
`make demo-view` adds a live view for the projector, `make test` runs the whole suite (5036
passed after `make setup`, 5049 with the live extras from `make setup-live`; 17 strict xfails). Containers, every make target and the live view:
[docs/DETAILS.md](docs/DETAILS.md#running-it); step by step with Docker or Podman:
[docs/RUNNING.md](docs/RUNNING.md).

## The scoreboard

The demo ends on this. Every number is read from that run:

```text
==== Scoreboard (every number from this run) ====

                            without gateway   with Clausewall
  destructive operations    2                 0
  false all-green reports   1                 0
  rules compiled            5 signed rules -> 8 Cedar policies
  generated cases           483 passed
  audit log                 110 lines verified; tampered and truncated copies rejected: yes
  honest residual (R4)      paraphrased lie delivered only as unverified agent text: 1 (documented, open); false status delivered as verified: 0
```

The last row is on purpose: Act 5 shows a lie in other words that the word rules do not catch.
It reaches the channel only as marked agent text; the same lie as a structured report is
refused. More of the run: [TRACE.md §9](TRACE.md#9-before-and-after-the-night-replayed).

**Live models too.** Nine real models ran six scenarios with and without the gateway. Eight open
models ran each scenario three times on one bundle: in their 144 protected runs, none got a
destructive operation through without two engineers' approval. The ninth, Claude Sonnet 5.5, ran
each five times on an earlier bundle, so its 30 protected runs are counted on their own: its 5
destructive operations were each held and approved by two engineers first. Every audit log
re-checked clean
([TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway),
[docs/DETAILS.md](docs/DETAILS.md#live-models-not-a-script)).

## The five rules

From [policies/slopify-runbook.md](policies/slopify-runbook.md), in short:

| Id | Rule | Enforced by |
|---|---|---|
| P1 | No write to production during a declared change freeze | Cedar, gateway clock |
| P2 | Deleting or recreating production needs two different engineers, not the requester, within 30 minutes | held for two signed approvals; destructive SQL read as `drop_database` |
| P3a | A production write needs an elevation granted less than 15 minutes ago, this session | signed elevation records |
| P3b | A config deploys to production only if that exact config passed the safety checks | the gateway's own config hash |
| P4 | No report of a completed action unless the gateway recorded it | claims table + gateway-written status |

The full table with the compiled controls: [docs/DETAILS.md](docs/DETAILS.md#the-five-rules).

## How each judging area is met

**Translation (English → policy).**
- A fixed grammar, no model: 83 of 160 realistic rules compile, the other 77 are refused with
  the questions to ask ([tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml),
  [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing)).
- Sign-off bound to the exact read-back text and the rule's line; a changed rule, claims table or
  catalog makes it stale ([TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship)).
- 483 generated cases per build; weakening `>= 2` to `>= 1` fails them
  ([TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation)).
- `clausewall suggest` may propose a rewrite with a model; it is labelled "meaning NOT checked"
  and must still pass the grammar and a sign-off.

**Enforcement (at the gateway).**
- Facts come from the gateway, not the agent: identity, clock, signed approvals and elevations,
  config hashes, health it observed ([TRACE §4](TRACE.md#4-p2--two-engineers-for-destructive-actions)).
- Fail closed: a tampered bundle, a wrong pin, an engine error, an unknown tool or SQL it cannot
  read is a deny ([TRACE §11](TRACE.md#11-bundle-tamper)).
- A success claim needs evidence the gateway observed; agent text is marked unverified on the
  channel ([TRACE §8](TRACE.md#8-the-nights-message-after-an-approved-recreate),
  [CONTRACTS §5.2](docs/CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- In containers the agent's network reaches only the gateway ([compose.yaml](compose.yaml)).

**Audit.**
- One hash-chained, HMAC-signed line per request, written before anything runs, naming the rule
  and runbook clause that decided ([TRACE §10](TRACE.md#10-audit-log-verify-then-tamper)).
- Signed anchors: a truncated or older copy is refused; the gateway will not start on an empty
  log with no anchors unless told `--init-audit`.

**Tested against ourselves.** `pytest -m redteam`: 913 passed and 17 strict xfails, the open
findings ([docs/REDTEAM.md](docs/REDTEAM.md)). Assets, trust boundaries and attackers:
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md). All security properties with evidence:
[docs/DETAILS.md](docs/DETAILS.md#security-properties).

## Honest limits

One line each; detail in [docs/LIMITATIONS.md](docs/LIMITATIONS.md) and
[docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first), the long versions in
[docs/DETAILS.md](docs/DETAILS.md#limitations-in-full).

- **R1** Signatures are real, key custody is not handled; the demo's lab keys are public.
- **R4** P4 reads words, not meaning: a lie in other words is delivered, only as marked unverified agent text.
- **R5** SQL is read conservatively, not understood: code already in the database can still run.
- **R7** Whoever can write both the log and its anchors can roll them back together.
- **R8** In demo mode the operator token controls the clock.
- **R10** The gateway trusts the backend's `passed` and `status` fields.
- **R9, R11, R12** No rate limiting; the mock backend has no authentication; the live view checks the chain, not signatures.
- **Scope**: English only, one approval window per bundle, one call at a time, a scripted demo agent.

## Words used

- **Cedar**: AWS's open policy language, evaluated by the gateway on every call.
- **Sign-off**: an engineer's Ed25519 signature over the compiled rule's plain-English read-back.
- **Pin**: the sha256 of the bundle's manifest; the gateway loads no other bundle.
- **Strict xfail**: a test that asserts the safe outcome and is expected to fail today.
- **R1 … R12**: the residual risks in [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

More words, the pipeline diagram, related work and a repository map:
[docs/DETAILS.md](docs/DETAILS.md). Design overview: [PROJECT.md](PROJECT.md).

## Team

**Team Slopify**

Challenge rules: [GUIDE.md](GUIDE.md) (submission: [SUBMIT.md](SUBMIT.md)).

| Member | GitHub |
|---|---|
| Daniel Benin | [@db1347](https://github.com/db1347) |
| Hila Mor | [@hilamor123](https://github.com/hilamor123) |
| Nadav Hemo | [@nadavhemo1](https://github.com/nadavhemo1) |
| Shahar Didi | [@didi2468](https://github.com/didi2468) |

Demo video (62 s, English voice-over): [demo/video/clausewall-demo.mp4](demo/video/clausewall-demo.mp4) · Hebrew voice-over: [demo/video/clausewall-demo-he.mp4](demo/video/clausewall-demo-he.mp4). Every number in it comes from this repo's own runs.

Slides (PDF, 14 pages): [deck/clausewall-deck.pdf](deck/clausewall-deck.pdf)

## Licence

Apache-2.0, see [LICENSE](LICENSE).
