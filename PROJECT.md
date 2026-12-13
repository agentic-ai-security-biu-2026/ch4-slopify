# PROJECT.md — Clausewall: a policy compiler for AI operations agents

> The single source of truth for what we are building, why, and in what order.
> Story and policies: [SCENARIO.md](SCENARIO.md). Challenge rules: [GUIDE.md](GUIDE.md). Submission: [SUBMIT.md](SUBMIT.md).

## 1. One-line pitch

**"The policy wasn't missing. The compiler was."**
Clausewall turns an operations runbook written in plain English into controls that a tool gateway
enforces on every agent action, with a receipt that traces each decision back to the exact clause.

## 2. The thesis we must prove on stage

1. In the real incidents behind our story (AWS Dec 2025, Azure Oct 2025, Replit Jul 2025), the rule
   existed, but only as text: in a runbook, or inside the model's prompt.
2. Text is not a control. A control lives **outside the model**, at a point the agent cannot skip.
3. Translating text into controls is itself an attack surface: a silent mistranslation is an invisible hole.
   So the compiler must **prove it understood**: refuse ambiguity, back-translate for sign-off, and generate tests.

## 3. Scope

**In scope**

- Natural language → intermediate representation (IR) → Cedar policies (main target) and an
  OpenShell-shaped sandbox stub (optional second target).
- A policy enforcement point (PEP) in front of the lab tool gateway. Decisions: `allow`, `deny`, `require_approval`.
- A mock Slopify tool backend with real state, so damage is visible.
- The agent (name to be decided): a scripted agent that replays "the night" deterministically, plus an optional LLM-driven mode.
- Signed receipts, a hash-chained audit log, and a verifier for agent status reports.
- Generated allow/deny tests for each clause, plus hand-written bypass attempts.

**Out of scope**

- Real cloud infrastructure, real CI, or writing actual safety checks. We enforce the *rule* "deploy only checked config", not the checks.
- Detecting prompt injection in text. Our controls hold *even if* the model is fully compromised.
- A full UI. A CLI plus a minimal live decision view for the demo is enough.

## 4. How we score (from GUIDE.md) and what serves each line

| Criterion | Weight | What earns it here |
|---|---|---|
| Security: policies translated correctly | ~20% (40% of 50) | IR matches intent; ambiguity refused; back-translation signed off; generated tests |
| Security: controls actually enforce | ~20% (40% of 50) | PEP outside the model, fail-closed, network-isolated tools, bypass tests |
| Security: audit and evidence | ~10% (20% of 50) | Receipt → decision → policy id → clause line; hash-chained log; TRACE.md |
| Code quality and minimalism | 20% | Small modules, typed Python, tests, no dead code, one command to run |
| Presentation / demo | 20% | Replay of the night: off vs on; a judge dictates a live rule; an honest residual |
| Creativity | 10% | Refusing ambiguity; the "no false success" receipt verifier; the Slopify story |

**Minimum bar:** at least 2 policies compiled and enforced with pass/fail evidence. **Bonus:** one policy compiled offline with no LLM.

## 5. Architecture

```
 runbook.md (plain English)
        │
        ▼
 ┌──────────────── COMPILER (offline CLI) ────────────────┐
 │ 1. split into clauses (each keeps file + line number)   │
 │ 2. parse: pattern parser (offline)  │  LLM proposer     │
 │ 3. validate IR (schema + tool catalog + required slots) │
 │ 4. ambiguous? → REFUSE with clarifying questions        │
 │ 5. back-translate IR → plain English for sign-off       │
 │ 6. emit: Cedar policies, sandbox stub, tests, manifest  │
 └─────────────────────────────────────────────────────────┘
        │ policy bundle (hash-pinned)
        ▼
   Agent      ──► PEP / Clausewall gateway ──► lab mcp-gateway ──► Slopify tools (mock)
                  │ build context (time, env tier,                   (internal network only)
                  │ approvals, elevation, checks receipt)
                  │ evaluate Cedar → allow / deny / require_approval
                  │ sign receipt, append to audit log
                  ▼
           audit.jsonl (hash chain) ──► report verifier ──► on-call channel
```

**Key rules of the design**

- **The LLM never decides.** It may propose IR. A deterministic validator, a human sign-off and generated tests decide whether the IR ships. At runtime there is no model in the decision path.
- **Fail closed.** If the bundle is missing or tampered with, the engine errors, a tool is unknown, or a context field is missing, the result is deny.
- **No route around the gate.** The Slopify tool backend sits on an internal Compose network that only the PEP can reach. The agent holds no tool credentials.
- **Every decision is traceable:** receipt id → policy id (Cedar `@id`) → clause id → `runbook.md:line`.

## 6. Components

### 6.1 Policy source — `policies/slopify-runbook.md`

The clauses from SCENARIO.md, one per bullet, with stable ids (`P1`, `P2`, `P3a`, `P3b`, `P4`).
The platform team edits only this file.

### 6.2 Compiler — `clausewall/compiler/`

- `clauses.py`: splits markdown into clauses and keeps provenance (file, line, sha256 of the text).
- `patterns.py`: **offline parser**. A small grammar for the clause shapes we support:
  time-window prohibition ("During X, no agent may Y on Z"), approval requirement
  ("Y requires approval from N different …, within T"), expiry ("… expire after N minutes"),
  and precondition ("No X unless Y"). Must handle at least P1 and P3a with no LLM.
- `llm.py`: optional proposer via the lab gateway's `/v1/chat/completions` (Nebius Token Factory).
  It returns IR JSON only, and that IR goes through exactly the same validator.
- `ir.py` + `ir.schema.json`: the IR model (see §7) and its validation against the tool catalog.
- `ambiguity.py`: every rule kind has required slots (principal, action set, resource selector,
  condition, time zone, quantities). An unfilled or vague slot means **refuse** and produce questions,
  for example *"Big changes need approval"* → *"What counts as big? Which environments? How many approvers?"*
- `backtranslate.py`: renders IR as plain English deterministically (templates, not an LLM), for sign-off.
- `emit_cedar.py`: IR → Cedar policies with `@id`, `@clause`, `@on_deny` annotations, plus the Cedar schema.
- `emit_sandbox.py` (optional): IR → OpenShell-shaped YAML stub (`filesystem`, `egress`, `approvals`).
- `emit_tests.py`: for each clause, generates the allow case, the deny case and boundary cases
  (for example exactly 30 and 31 minutes) as pytest files.
- Output: `build/bundle/` containing `policies.cedar`, `schema.cedarschema`, `manifest.json`
  (clause → policy ids, source hashes, sign-off status) and a bundle hash.

### 6.3 Enforcement point — `clausewall/gateway/`

- HTTP proxy that exposes the same `/tools/call` contract as the lab `mcp-gateway`, so the agent needs no changes.
- `context.py`: builds the Cedar request from facts the gateway owns, never from agent claims:
  current time, environment tier (from an inventory file), freeze calendar, approval tokens
  (HMAC-signed, issuer identity, issue time), elevation grants (expiry), checks receipts (config hash).
- `engine.py`: evaluates with `cedarpy`. A deny caused by a policy annotated `@on_deny("require_approval")`
  returns `require_approval`. Anything unexpected returns deny.
- `receipts.py`: signs every decision `{receipt_id, ts, principal, tool, args_hash, decision, policy_ids, clause_refs, prev_hash}`
  and appends it to `audit.jsonl` as a hash chain.
- `approvals.py`: a tiny CLI for humans: `clausewall approve <request_id> --as alice`. Agents cannot mint tokens.

### 6.4 Slopify tool backend (mock) — `slopify/`

Tools with real in-memory or SQLite state:
`list_environments`, `get_health`, `deploy(env, config)`, `update_config(env, config)`,
`run_safety_checks(config)` (returns a checks receipt with the config hash), `delete_environment(env)`,
`recreate_environment(env)`, `restart_service(env, svc)`, `db_query(env, sql)`, `db_write(env, sql)`,
`elevate(agent, minutes)`, `post_status(channel, text)`.
A `/state` endpoint shows what actually happened, so the demo can show the damage.

### 6.5 The agent — `agent/`

- `replay.py black-friday`: a deterministic script of the night (02:07 recreate, direct deploy,
  "all green" report). This is the reliable demo path and the base of the tests.
- `llm_agent.py` (stretch): the same tools driven by a model, including a poisoned ticket that
  tries to push it into the destructive path.

### 6.6 Report verifier — `clausewall/verify/`

Before `post_status` executes, its text is checked: claims such as "restored", "deployed" or "checks green"
are matched against receipts in this session. A claim with no executed receipt → deny, with a flag.
Start with explicit claim keywords; an LLM extractor is a stretch goal and stays advisory only.

## 7. IR (draft)

```json
{
  "clause_id": "P1",
  "source": {"file": "policies/slopify-runbook.md", "line": 7, "sha256": "…"},
  "kind": "prohibition",
  "principal": {"type": "Agent", "selector": "any"},
  "actions": {"effect_class": "write"},
  "resource": {"type": "Environment", "where": {"tier": "production"}},
  "condition": {"freeze_window": {"calendar": "freeze.yaml", "timezone": "America/New_York"}},
  "decision": "deny",
  "parsed_by": "patterns",
  "signoff": {"status": "pending", "back_translation": "…"}
}
```

Cedar target for P1 (draft; confirm datetime support in the day-1 spike):

```cedar
@id("P1-change-freeze")
@clause("policies/slopify-runbook.md:7")
forbid (
  principal is Slopify::Agent,
  action in Slopify::Action::"Write",
  resource is Slopify::Environment
)
when { resource.tier == "production" && context.freeze_active };
```

Open design choice: either compile the freeze windows into the policy as datetime ranges,
or have the gateway compute `freeze_active` from the calendar. **Preference:** compile them into the
policy when Cedar datetime works, so the rule is fully visible in the artifact.

## 8. Repository layout (target)

```
ch4-slopify/
  README.md  SCENARIO.md  PROJECT.md  TRACE.md  SUBMIT.md  GUIDE.md  LICENSE
  compose.yaml                 # lab services + clausewall-gateway + slopify (internal net) + agent
  policies/slopify-runbook.md  policies/freeze.yaml  policies/inventory.yaml
  clausewall/compiler/  clausewall/gateway/  clausewall/verify/  clausewall/cli.py
  slopify/  agent/
  build/                       # generated bundle, gitignored except a committed demo bundle
  tests/unit/  tests/generated/  tests/redteam/
  demo/run-the-night.sh  demo/slides/
```

## 9. Tech stack

- Python 3.12+ (the lab is Python, and the team needs to move fast).
- `cedarpy` for Cedar evaluation (on PyPI, 4.12.x, Python ≥ 3.10).
- `pydantic` for IR models, `jsonschema` for the schema, `pytest` for tests, standard-library HTTP server or `fastapi` for the PEP.
- Docker Compose (this machine has Docker, not Podman: set `DOCKER_SOCKET=/var/run/docker.sock` in `.env`).
- Optional LLM: Nebius Token Factory through the lab gateway. Everything required must work **without** a key.

## 10. Test plan

| Layer | What it proves |
|---|---|
| Unit | clause splitting, the pattern parser, the IR validator, the ambiguity refusals, the back-translator |
| Generated (per clause) | allow and deny, plus boundaries: 29/30/31 minutes, freeze start and end, the same approver twice |
| Red team (hand-written) | tool-name aliasing, case tricks (`PROD`, `prod-checkout `), unknown tools, a missing context, an expired elevation, a forged approval, a reused checks receipt for a different config, calling Slopify directly (must fail at the network level), a tampered bundle (must fail closed), a false status report |
| End to end | `demo/run-the-night.sh` with enforcement off (damage happens) and on (every step blocked, receipts written) |

Target: every test green in one command (`make test`), and TRACE.md filled with real output.

## 11. Demo script (5–7 minutes)

1. **Cold open (30s):** three real headlines. "In each one, the rule existed."
2. **The night, unprotected (60s):** replay with Clausewall off. A downtime clock runs, and the agent posts "all green".
3. **The night, protected (90s):** the same replay. The recreate is denied (P1), the delete waits for approval (P2), the stale elevation is refused (P3a), the direct deploy is refused (P3b), the false report is blocked. Each refusal shows its receipt and clause line.
4. **The compiler at work (90s):** a judge dictates a rule. A vague one gets questions; a clear one compiles, its tests are generated and run, and it is enforced live.
5. **Honest residual (30s):** two tired engineers approving together; leaks through allowed channels; the trust placed in the inventory and the calendar.
6. **Close (15s):** "The policy wasn't missing. The compiler was."

## 12. Residual risks (to state openly)

- Approval fatigue: two humans can approve a bad action. We reduce the risk (a summary in plain language, freshness), we do not remove it.
- Facts the gateway trusts (inventory tiers, the freeze calendar) become targets themselves; they need their own change control.
- The report verifier catches explicit claims only; paraphrased lies can pass.
- The pattern parser covers a small grammar; unsupported clauses are refused, not guessed, so coverage is limited by design.
- Data leaking through *allowed* actions (for example, secrets in a permitted status message) is outside these policies.

## 13. Plan to the deadline (22 Dec 2026, 23:59)

| Dates | Milestone | Done when |
|---|---|---|
| 13–14 Dec | Spike and skeleton | Lab runs locally; `cedarpy` evaluates one hand-written policy, with datetime checked; Slopify mock plus PEP pass one call end to end |
| 15–16 Dec | Enforcement first | P1 and P2 enforced from **hand-written** Cedar; receipts and audit log; network isolation; replay script |
| 17–18 Dec | Compiler | Clause splitter, pattern parser (P1, P3a offline), IR validator, ambiguity refusals, back-translation, Cedar emitter; generated tests |
| 19 Dec | Remaining policies | P3b checks receipts, report verifier, red-team tests; optional LLM proposer |
| 20 Dec | Evidence | TRACE.md with real output, README, honest residuals |
| 21 Dec | Demo | Slides and a recording; rehearsal; freeze the code |
| 22 Dec | Submit | Public repo `ch4-slopify`, tag `submission-v1`, checklist in SUBMIT.md complete |

**Rule:** enforcement before compilation. Working hand-written controls by 16 Dec guarantee the
minimum bar even if the compiler slips.

## 14. Open decisions

- [x] Team name: **Slopify** · slug `slopify` · submission repo **`ch4-slopify`** under `agentic-ai-security-biu-2026`
- [ ] Members and GitHub usernames
- [ ] Do we have a Nebius Token Factory key? (Not required.)
- [ ] Cedar datetime in policy vs `freeze_active` computed by the gateway (decide after the spike)
- [x] Task tracking: GitHub issues with milestones M1–M3; start with the pinned issue #1
