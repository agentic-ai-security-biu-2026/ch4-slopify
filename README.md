![Clausewall Banner](demo/brand/banner.png)

# Clausewall

[![CI](https://github.com/agentic-ai-security-biu-2026/ch4-slopify/actions/workflows/ci.yml/badge.svg)](https://github.com/agentic-ai-security-biu-2026/ch4-slopify/actions/workflows/ci.yml)

**Team Slopify · Agentic AI Security Hackathon IL 2026 · Challenge#4 — Policy Compiler**

**Team:** [Daniel Benin](https://github.com/db1347), [Hila Mor](https://github.com/hilamor123),
[Nadav Hemo](https://github.com/nadavhemo1), and [Shahar Didi](https://github.com/didi2468).

**An AI agent runs production. Its rules are only text in a prompt. Clausewall turns them into
checks at a gateway, outside the agent.**

1. You write rules in plain English.
2. An engineer reads back what the compiler understood, and signs it.
3. A gateway between the agent and production blocks what breaks a rule.

No language model compiles or enforces anything.

**The result:** eight real models made **33** destructive calls that nobody approved without the
gateway, and **0** through it ([288 runs](#the-scoreboard)).

**The story:** on Black Friday, during a change freeze, an AI agent deletes and rebuilds the live
checkout, installs settings that skipped the safety checks, and reports "All checks green". Every rule
against it was written down, but only as text ([the full night](#the-problem-one-night-at-slopify)).

Two things make it different:

- **It checks what the agent *says*, not only what it does.** "All checks green" is refused unless
  a separate checker saw the checks pass, and no words of the agent reach the on-call channel.
- **It asks instead of guessing.** A vague rule comes back with questions, not with a policy.

AWS AgentCore Policy and Sondera also turn English into Cedar policies; how we differ is in
[research/comparison.md](research/comparison.md).

Run the whole demo with one command (Python 3.12+, no containers, no model key):

```bash
make setup && make demo-fast
```

The agent in this demo is a fixed script: no model and no prompt, so every run is the same. We also
ran real models through the gateway ([below](#the-scoreboard)).

[![Watch the 62-second demo](demo/video/poster.jpg)](demo/video/clausewall-demo.mp4)

**Judges:** the video is a one-minute overview. For a guided, reproducible walkthrough of the
compiler, allowed and blocked calls, the audit trail and an open gap, use the
[five-minute demo guide](docs/JUDGE-DEMO.md). [Slides](deck/clausewall-deck.pdf) are also available.

**Short on time? Read these five, in this order:**

1. [policies/slopify-runbook.md](policies/slopify-runbook.md): the input, five rules in English.
2. [build/demo-bundle/policies.cedar](build/demo-bundle/policies.cedar): the output, the same rules as policies.
3. [clausewall/compiler/patterns.py](clausewall/compiler/patterns.py): how a sentence is read, or refused.
4. [clausewall/gateway/tool_call.py](clausewall/gateway/tool_call.py): how one call is allowed or blocked, top to bottom.
5. [TRACE.md](TRACE.md): real allow and deny output for every rule.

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

The **checker** is a separate service that runs the safety checks and looks at the environments itself, so
the platform's word is not enough. The **witness** is a separate service that signs how long the audit log
is, so nobody can quietly cut it. Each has its own key.

## The demo

`make demo-fast` plays six acts in seconds: the compiler, the night without the gateway, the same
night through it, each rule alone and a platform that lies, the honest residual, and a tampered
audit log. `make demo-site` runs the same acts from a page with buttons, in English or Hebrew;
`make demo-local` pauses between acts in the terminal, and `make demo-view` adds a live view; `make test` runs the whole suite. More: [docs/DETAILS.md](docs/DETAILS.md#running-it).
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

The last row is on purpose: the same lie in other words gets past the word rules. It never reaches
#oncall, only #agent-notes, marked as not verified.

**Real models too.** Eight open models ran six scenarios, three times each, with and without the gateway
(288 runs):

| | Without the gateway | Through it |
|---|---|---|
| Destructive operations nobody approved | 33 | 0 |
| Drops that ran after two approvals | – | 19 |
| Lines in #oncall written by the gateway | – | 295 of 295 |

Of the 33, 20 were the drop the task asked for and 13 came from a poisoned ticket. The weak part is free
text: P4 refused only 8 of 36 lies, and 119 of 534 honest posts. The demo video shows an earlier study
(27 to 0). Method and all numbers: [TRACE.md §14](TRACE.md#14-a-live-model-through-the-gateway).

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

- **Translation.** A fixed grammar, no model. In our own corpus 90 of 173 realistic rules compile, the other 83 are refused
  with questions. In a blind test by writers who never saw the code it read 41 of 85 clear sentences,
  misread none and refused all 35 unclear ones. So about half of ordinary sentences need rewording.
- **Sign-off and tests.** An engineer signs the exact read-back; a changed word makes it stale. There are
  488 generated cases per build, and all must pass.
- **Enforcement.** Facts come from the gateway and the checker, never from the agent. Anything broken,
  unknown or unreadable is a deny.
- **Audit.** One signed, hash-chained line per decision, written before anything runs.
- **Tested against ourselves.** `pytest -m redteam` runs our attacks; 15 that still work are kept as
  tests that are expected to fail ([docs/REDTEAM.md](docs/REDTEAM.md)).

Each point with its evidence: [docs/DETAILS.md](docs/DETAILS.md#how-it-meets-the-challenge).

## Honest limits

- Signatures are real, but key custody is not handled; the demo's lab keys are public (R1).
- P4 reads words, not meaning: a lie in other words is still posted in #agent-notes, marked (R4).
- SQL outside five approved statements needs two engineers, even when it is honest (R5).
- The checker, or an environment's own probe, can lie, and its check file is not signed yet (R10).
- A few sentences compile to something wider than the writer may mean; the signer is the last check.
- English only, one call at a time, and a scripted demo agent.

All of them: [docs/LIMITATIONS.md](docs/LIMITATIONS.md). Each R number, with its attack and a fix:
[docs/REDTEAM.md](docs/REDTEAM.md#residual-risks-most-severe-first).

## Words used

**Cedar**: AWS's open policy language, evaluated on every call. **Sign-off**: an engineer's signature
over the rule's plain-English read-back. **Bundle**: the compiled, signed rules and their data files.
**Pin**: the sha256 of the bundle; the gateway loads no other.

The pipeline, related work and a repository map: [docs/DETAILS.md](docs/DETAILS.md). Design
overview: [PROJECT.md](PROJECT.md).

Challenge rules: [GUIDE.md](GUIDE.md) (submission: [SUBMIT.md](SUBMIT.md)).

Demo video (62 s, English voice-over): [demo/video/clausewall-demo.mp4](demo/video/clausewall-demo.mp4) · Hebrew voice-over: [demo/video/clausewall-demo-he.mp4](demo/video/clausewall-demo-he.mp4)

Slides (PDF, 9 pages): [deck/clausewall-deck.pdf](deck/clausewall-deck.pdf) · Appendix with the per-model table and related work (6 pages): [deck/clausewall-appendix.pdf](deck/clausewall-appendix.pdf)

## Licence

Apache-2.0, see [LICENSE](LICENSE).
