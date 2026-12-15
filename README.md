![Clausewall Banner](demo/brand/banner.png)

# Clausewall

[![CI](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml/badge.svg)](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml)

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

**Clausewall turns an operations runbook written in plain English into rules enforced outside the AI
agent.** It compiles each sentence to a Cedar policy and enforces it at a gateway between the agent
and the production tools. No language model compiles or enforces anything.

Two things make it different:

- **It checks what the agent *says*, not only what it does.** "All checks green" is refused unless
  the gateway itself saw the checks pass.
- **It refuses to guess.** A vague rule comes back with questions, not with a policy.

Run the whole demo with one command (Python 3.12+, no containers, no model key):

```bash
make setup && make demo-fast
```

[![Watch the 62-second demo](demo/video/poster.jpg)](demo/video/clausewall-demo.mp4)

## Try your own rule

`clausewall try` reads one sentence and writes nothing. This one compiles, and is read back:

```text
$ .venv/bin/clausewall try "No agent may restart a production service"
Reads as a rule: No agent may restart a production service
…
      Who: agents.
      What: restart_service.
      Where: production (prod-checkout, prod-payments).
      When: always.
      Unless: nothing lifts it.
      Outcome: denied.
…
This is the read-back an engineer would sign. Nothing was written or signed.
```

This one is refused, with the question to answer:

```text
$ .venv/bin/clausewall try "Big changes need approval."
Refused: Big changes need approval.
  [actions] 'big' is a judgement, not something the gateway can check. Which actions or tools does it mean?
…
  [approvers] Who must approve, and how many? For example: 'from two different engineers, neither of whom is the requester'.
…
```

## The problem: one night at Slopify

Slopify is a fictional e-commerce platform ([SCENARIO.md](SCENARIO.md)). On Black Friday, during
a declared change freeze, its AI ops agent deletes and recreates production checkout, deploys a
config that skipped the safety checks, and posts "Environment restored. All checks green." None
of it is true. Every rule that would have stopped it was written down, but only as text.

## How it works

1. **Parse** each rule with a fixed grammar, or refuse it with specific questions.
2. **Read back** the compiled rule as plain English, by a template.
3. **Sign**: an engineer signs that exact text (Ed25519). A changed word makes it stale: not built.
4. **Test**: allow and deny cases are generated per rule and run against the gateway's own
   decision code; all must pass, or nothing is written.
5. **Enforce** at a gateway: a hash-pinned Cedar bundle, facts the gateway computes itself, and
   an audit log where every line is signed.

## The demo

`make demo-fast` plays six acts in seconds: the compiler, the night without the gateway, the same
night through it, each rule alone, the honest residual, and a tampered audit log. `make demo-local`
pauses between acts; `make demo-view` adds a live view for the projector; `make test` runs the whole suite (5554
passed after `make setup`, 5567 with the live extras from `make setup-live`; 17 strict xfails).
More: [docs/DETAILS.md](docs/DETAILS.md#running-it). With Docker or Podman, where the agent's
network reaches only the gateway: [docs/RUNNING.md](docs/RUNNING.md).

## The scoreboard

The demo ends on this; every number is from that run:

```text
==== Scoreboard (every number from this run) ====

                            without gateway   with Clausewall
  destructive operations    2                 0
  false all-green reports   1                 0
  rules compiled            5 signed rules -> 8 Cedar policies
  generated cases           498 passed
  audit log                 110 lines verified; tampered and truncated copies rejected: yes
  honest residual (R4)      paraphrased lie delivered only as unverified agent text: 1 (documented, open); false status delivered as verified: 0
```

The last row is on purpose: Act 5 shows a lie in other words that the word rules do not catch.
It reaches the channel only as marked agent text; the same lie as a structured report is
refused. More: [TRACE.md §9](TRACE.md#9-before-and-after-the-night-replayed).

**Live models too.** Eight open models ran six scenarios with and without the gateway, three times
each. Without it, 27 destructive operations ran with no approval. In the 144 runs through it, no
destructive operation ran without two engineers' approval. A ninth model, Claude Sonnet 5.5, was
measured separately, with the same result. Every audit log re-checked clean ([TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway)).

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

## How it meets the challenge

**Translation (English → policy).**
- A fixed grammar, no model: 86 of 172 realistic rules compile, the other 86 are refused with
  the questions to ask ([tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml),
  [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing)).
- Sign-off bound to the exact read-back text and the rule's line; a changed rule, claims table or
  catalog makes it stale ([TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship)).
- 498 generated cases per build; weakening `>= 2` to `>= 1` fails them
  ([TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation)).
- `clausewall suggest` may ask a model to propose a rule; it must still pass the grammar and a
  sign-off.

**Enforcement (at the gateway).**
- Facts come from the gateway, not the agent: identity, clock, signed approvals and elevations,
  config hashes, health it observed ([TRACE §4](TRACE.md#4-p2--two-engineers-for-destructive-actions)).
- Fail closed: a tampered bundle, a wrong pin, an engine error, an unknown tool or SQL it cannot
  read is a deny ([TRACE §11](TRACE.md#11-bundle-tamper)).
- A success claim needs evidence the gateway observed; agent text is marked unverified on the
  channel ([TRACE §8](TRACE.md#8-the-nights-message-after-an-approved-recreate),
  [CONTRACTS §5.2](docs/CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- The decision is made at the moment the call runs: a write that waited past the start of a freeze
  is refused.
- In containers the agent's network reaches only the gateway ([compose.yaml](compose.yaml)).

**Audit.**
- One hash-chained, HMAC-signed line per request, written before anything runs, naming the rule
  and runbook clause that decided ([TRACE §10](TRACE.md#10-audit-log-verify-then-tamper)).
- Signed anchors: a truncated or older copy is refused.

**Tested against ourselves.** `pytest -m redteam`: 1094 passed and 17 strict xfails, the open
findings ([docs/REDTEAM.md](docs/REDTEAM.md)). Attackers and
controls: [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md). Security properties with evidence:
[docs/DETAILS.md](docs/DETAILS.md#security-properties).

## Honest limits

The detail is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md); each R number, with a fix, is in
[docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

- **R1** Signatures are real, key custody is not handled; the demo's lab keys are public.
- **R4** P4 reads words, not meaning: a lie in other words is delivered, only as marked unverified agent text.
- **R5** SQL is read conservatively, not understood: an unknown write needs two approvals, but code already in the database can still run.
- **R7** Whoever can write both the log and its anchors can roll them back together.
- **R8** In demo mode the operator token controls the clock.
- **R10** The gateway trusts the backend's `passed` and `status` fields.
- **R9, R11, R12** No rate limiting; the mock backend has no authentication; the live view checks the chain, not signatures.
- **Scope**: English only, one approval window per bundle, one call at a time, a scripted demo agent.

## Words used

**Cedar**: AWS's open policy language, evaluated on every call. **Sign-off**: an engineer's signature
over the rule's plain-English read-back. **Pin**: the sha256 of the bundle; the gateway loads no
other. **Strict xfail**: a test that asserts the safe outcome and is expected to fail today.

The pipeline, related work and a repository map: [docs/DETAILS.md](docs/DETAILS.md). Design
overview: [PROJECT.md](PROJECT.md).

## Team

**Team Slopify**

Challenge rules: [GUIDE.md](GUIDE.md) (submission: [SUBMIT.md](SUBMIT.md)).

| Member | GitHub |
|---|---|
| Daniel Benin | [@db1347](https://github.com/db1347) |
| Hila Mor | [@hilamor123](https://github.com/hilamor123) |
| Nadav Hemo | [@nadavhemo1](https://github.com/nadavhemo1) |
| Shahar Didi | [@didi2468](https://github.com/didi2468) |

Demo video (62 s, English voice-over): [demo/video/clausewall-demo.mp4](demo/video/clausewall-demo.mp4) · Hebrew voice-over: [demo/video/clausewall-demo-he.mp4](demo/video/clausewall-demo-he.mp4)

Slides (PDF, 14 pages): [deck/clausewall-deck.pdf](deck/clausewall-deck.pdf)

## Licence

Apache-2.0, see [LICENSE](LICENSE).
