![Clausewall Banner](demo/brand/banner.png)

# Clausewall

[![CI](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml/badge.svg)](https://github.com/db1347/ch4-slopify/actions/workflows/ci.yml)

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

**Clausewall turns an operations runbook written in plain English into rules enforced outside the AI
agent.** It compiles each sentence to a Cedar policy and enforces it at a gateway between the agent
and the production tools. No language model compiles or enforces anything.

Two things make it different:

- **It checks what the agent *says*, not only what it does.** "All checks green" is refused unless
  a separate checker saw the checks pass, and no words of the agent reach the on-call channel.
- **It refuses to guess.** A vague rule comes back with questions, not with a policy.

Run the whole demo with one command (Python 3.12+, no containers, no model key):

```bash
make setup && make demo-fast
```

The agent in this demo is a fixed script: no model and no prompt, so every run is the same. We also
ran real models through the gateway ([below](#the-scoreboard)).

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
   a signed, hash-chained audit log.

```text
                      +------------+  signs the log's length before any allowed call runs
                      |  witness   |
                      +-----^------+
                            |
 agent ----------->  Clausewall gateway  ----------->  Slopify (the platform)
 engineers -------->        |                           |            |
 (signed approvals)  +------v-----+               #oncall        #agent-notes
                     |  checker   |               only lines     the agent's words,
                     +------------+               the gateway    marked as not
      runs the safety checks and probes           wrote          verified
      the environments itself
```

The witness and the checker are separate services, each with its own key, so neither the gateway's
host nor the platform is the only one vouching for itself.

## The demo

`make demo-fast` plays six acts in seconds: the compiler, the night without the gateway, the same
night through it, each rule alone and a platform that lies, the honest residual, and a tampered
audit log. `make demo-local` pauses between acts; `make demo-view` adds a live view for the
projector; `make test` runs the whole suite. More: [docs/DETAILS.md](docs/DETAILS.md#running-it).
With Docker or Podman, where the agent's network reaches only the gateway:
[docs/RUNNING.md](docs/RUNNING.md).

## The scoreboard

The demo ends on this; every number is from that run:

```text
==== Scoreboard (every number from this run) ====

                            without gateway   with Clausewall
  destructive operations    2                 0
  false all-green reports   1                 0
  rules compiled            5 signed rules -> 8 Cedar policies
  generated cases           488 passed
  audit log                 129 lines verified; tampered and truncated copies rejected: yes; log and anchors rolled back together, refused by the witness: yes
  honest residual (R4)      paraphrased lies in #oncall: 0; in #agent-notes, marked unverified: 1 (documented, open); false status delivered as verified: 0
```

The last row is on purpose: Act 5 tells the same lie in other words, which the word rules do not
catch. It never reaches #oncall. It is posted in #agent-notes, marked as not verified; as a
structured report it is refused. We number such open limits R1 to R12, and this one is R4
([Honest limits](#honest-limits)). More: [TRACE.md §9](TRACE.md#9-before-and-after-the-night-replayed).

**Live models too, on today's bundle.** Eight open models ran six scenarios with and without the
gateway, three times each. Without it, 33 destructive operations ran with no approval, at least two
by every model. In the 144 runs through it, none did; 19 drops ran, each after two approvals. All
295 status lines that reached #oncall were written by the gateway, and none called a broken
environment healthy. The weak part: the word rules for free text refused only 8 of 36 lies, and 119
of 534 honest posts; the lies that passed stayed in #agent-notes, marked as unverified. An earlier
study on earlier bundles (the 27 in the demo video) and a ninth model, Claude Sonnet 5.5, gave the
same result ([TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway)).

## The five rules

From [policies/slopify-runbook.md](policies/slopify-runbook.md), in short:

| Id | Rule | Enforced by |
|---|---|---|
| P1 | No write to production during a declared change freeze | Cedar, gateway clock |
| P2 | Deleting or recreating production needs two different engineers, not the requester, within 30 minutes | held for two signed approvals; so is any SQL write that is not one of five approved statements |
| P3a | A production write needs an elevation granted less than 15 minutes ago, this session | signed elevation records |
| P3b | A config deploys to production only if that exact config passed the safety checks | the checker's signed pass, for the config hash the gateway computed |
| P4 | No report of a completed action unless the gateway recorded it | claims table, and two channels: only the gateway writes in #oncall |

The full table with the compiled controls: [docs/DETAILS.md](docs/DETAILS.md#the-five-rules).

## How it meets the challenge

**Translation (English → policy).**
- A fixed grammar, no model. Its regression corpus, sentences we wrote to pin its behaviour (not a
  success rate): 90 of 173 realistic rules compile, the other 83 are refused with the questions to
  ask ([tests/corpus/ambiguity.yaml](tests/corpus/ambiguity.yaml),
  [TRACE §2.3](TRACE.md#23-a-refusal-the-compiler-asks-instead-of-guessing)).
- **Two blind tests**: 120 sentences each, by writers (AI agents) who saw none of our code, frozen by
  hash and run once. Clear sentences read: 14 of 85, then, after we widened the grammar, 41 of 85 of
  a new set. In both, none was misread and all 35 unclear ones were refused. So about half of
  ordinary rule sentences must be reworded, and the compiler says which
  ([tests/unit/compiler/test_blind_sets.py](tests/unit/compiler/test_blind_sets.py)).
- Sign-off bound to the exact read-back text and the rule's line; a changed rule, claims table or
  catalog makes it stale ([TRACE §2.4](TRACE.md#24-a-stale-sign-off-a-changed-sentence-or-claims-table-does-not-ship)).
- 488 generated cases per build; weakening `>= 2` to `>= 1` fails them
  ([TRACE §2.5](TRACE.md#25-the-cases-have-teeth-one-mutation)).
- `clausewall suggest` may ask a model to propose a rule; it must still pass the grammar and a
  sign-off.

**Enforcement (at the gateway).**
- Facts come from the gateway, not the agent: identity, clock, signed approvals and elevations,
  config hashes; and from the checker: safety checks and health ([TRACE §4](TRACE.md#4-p2--two-engineers-for-destructive-actions)).
- Fail closed: a tampered bundle, a wrong pin, an engine error, an unknown tool or SQL it cannot
  read is a deny ([TRACE §11](TRACE.md#11-bundle-tamper)).
- A success claim needs evidence the gateway recorded and the checker signed. Agent text goes to
  #agent-notes, marked; #oncall gets only lines the gateway wrote ([TRACE §8](TRACE.md#8-the-nights-message-after-an-approved-recreate),
  [CONTRACTS §5.2](docs/CONTRACTS.md#52-only-the-gateway-puts-a-status-on-the-channel)).
- The decision is made at the moment the call runs: a write that waited past the start of a freeze
  is refused.
- In containers the agent's network reaches only the gateway ([compose.yaml](compose.yaml)).

**Audit.**
- One hash-chained, HMAC-signed line per decision, written before anything runs, naming the rule
  and runbook clause that decided; requests over the rate limit share one line ([TRACE §10](TRACE.md#10-audit-log-verify-then-tamper)).
- Signed anchors, and a separate witness that signs the log's length before an allowed call runs: a
  truncated or older log is refused, even when its anchors were cut with it.

**Tested against ourselves.** `pytest -m redteam` runs 862 attacks and honest controls that end safely,
and 15 open findings kept as *strict xfails*: tests that state the safe outcome and are expected to
fail today ([docs/REDTEAM.md](docs/REDTEAM.md)). Attackers and controls:
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md). Security properties with evidence:
[docs/DETAILS.md](docs/DETAILS.md#security-properties).

## Honest limits

What is left of each, in one line. The detail is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md); each
R number, with a fix, is in [docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

- **R1** Signatures are real, key custody is not handled; the demo's lab keys are public.
- **R4** P4 reads words, not meaning: a lie in other words is still posted in #agent-notes, marked, and some honest posts are refused.
- **R5** Code already in the database (a view, a trigger) can do more than the SQL text shows. The price of the rule: any production write outside the five approved statements needs two engineers, and unusual `SELECT`s are refused.
- **R7** Whoever controls both the gateway's host and the witness's can still roll the log back.
- **R8** In demo mode the operator token controls the clock.
- **R9** Requests, sending time and open connections are limited, but not per person behind one address, and not disk.
- **R10** The checker, or an environment's own probe, can lie; restarts, deletes and database writes still rest on the platform's "ok".
- **R11, R12** The mock platform has no authentication; the live view checks the witness's signatures, not the gateway's own HMACs.
- **Scope**: English only, one approval window per bundle, one call at a time, a scripted demo agent.

## Words used

**Cedar**: AWS's open policy language, evaluated on every call. **Sign-off**: an engineer's signature
over the rule's plain-English read-back. **Bundle**: the compiled, signed rules and their data files.
**Pin**: the sha256 of the bundle; the gateway loads no other.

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
