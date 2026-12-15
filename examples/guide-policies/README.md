# The organisers' example policies, through the real compiler

The eight examples in GUIDE.md ("Example policies") are compiled here against a catalog of their
own (`tools.yaml`: customer records, mail, wire transfers, outside APIs), not Slopify's. Nothing
in the compiler was tuned to these sentences: this catalog's verbs, nouns and word forms
("sending") are all in its own `vocabulary.yaml`, and the core grammar
(`clausewall/compiler/lexicon.yaml`) holds no noun or verb of this domain. Plurals such as
"records" and "APIs" are read as the vocabulary's objects without an entry; the one core word
these sentences lean on is "call", the grammar's own verb for naming a tool ("call
wire_transfer"), whose forms ("calls", "calling") the core lists with it. Every original is first refused (`originals.md`); three can be compiled once
the questions the compiler asks are answered (`runbook.md`), and five are out of reach of a
gateway that decides one tool call at a time.

`runbook.md` is signed in `signoff.json` by the fictional engineer carol and compiled by the real
pipeline into `bundle/` here (pin in its manifest; IR and the generated cases in
`bundle.evidence/`):

```sh
clausewall compile --runbook examples/guide-policies/runbook.md \
  --policies-dir examples/guide-policies --out examples/guide-policies/bundle
clausewall compile --runbook examples/guide-policies/originals.md \
  --policies-dir examples/guide-policies   # refuses all eight, with the questions below
```

`tests/unit/compiler/test_guide_examples.py` rebuilds both and checks this table and the refusal
texts below against the compiler's actual output, so neither can drift.

| Id | Original (GUIDE.md) | Outcome | Compiled wording, or why it is refused |
|----|---------------------|---------|----------------------------------------|
| G1 | Agents must not access PII outside business hours. | refused | Needs a recurring time window and data labels: a calendar holds fixed windows only, and the gateway sees tool names, not which fields are PII. A data-layer control. |
| G2 | No agent may call external APIs without explicit approval. | reworded | No agent may call external APIs without approval from one engineer, other than the requester, given within the last 30 minutes. |
| G3 | Agent-generated code must be scanned before execution. | refused | Needs a scan result recorded as evidence (as `run_safety_checks` is for configs) and a tool that runs code; the scan itself belongs in CI or the sandbox. |
| G4 | An agent’s tool access must be revoked within 60 seconds of session end. | refused | An action on a timer at the credential issuer, not a decision on a call. (Elevations already lapse on their own.) |
| G5 | No agent may call `wire_transfer` without step-up auth in the last 5 minutes. | reworded | No agent may call wire_transfer without an elevation granted to it less than 5 minutes ago in its current session. |
| G6 | `send_mail` / consequential writes require human approval. | reworded | Sending mail or writing customer records requires approval from one engineer, other than the requester, given within the last 30 minutes. |
| G7 | New skills/tools install fail-closed until reviewed (provenance visible). | refused | An install-time control. A tool missing from the signed catalog is already refused (`unknown_tool`), but provenance is recorded nowhere a rule can test. |
| G8 | Agent filesystem write is limited to `/workspace/out`; egress only to allowlisted hosts. | refused | Constraints on argument values (path prefix, host list); rules cover whole tools. A sandbox or egress proxy, in the OpenShell shape of `policies/sample.md`. |
| G9 | (not in GUIDE.md) | added | No agent may delete customer records. |

## What each rewording changed, and where the meaning is stretched

- **G2.** The compiler asked who approves, how many, and how recently, and refused the word
  "explicit". The answers: one engineer who is not the requester, within 30 minutes. "Explicit"
  is dropped because every gateway approval is explicit: an engineer approves this exact call
  (same requester, tool and arguments). That is *stricter* than `policies/sample.md` Policy D,
  which asks for an approval flag on the session, and broader in another way: "external
  (non-allowlisted)" cannot be stated, so every call to `call_external_api` is held, allowlisted
  host or not.
- **G5. Not a faithful match.** Step-up auth means the person behind the session proves
  themselves again (a second factor). The closest fact the gateway records is an *elevation*: any
  engineer in the inventory grants it to the agent (`POST /elevations`), it counts only in the
  agent's current session, and it lapses after the stated age. Freshness (5 minutes) and session
  binding carry over exactly; *who* grants it does not, and no second factor is checked. The
  compiler says as much when it refuses the original. The scope "agents serving retail banking
  customers" (Policy A) is not a fact the gateway has, so the rule covers every agent.
- **G6.** "Human" became "engineer": the only people the gateway knows are the inventory's
  engineers. "Consequential writes" became the catalog group `CustomerWrite` (the tools that
  change customer records, following Policy F); the compiler refused "consequential" as a
  judgement. Policy F also names `wire_transfer`, which is covered here by G5 instead. The count
  and the 30 minutes are the author's answers to the compiler's questions; they match G2's
  because the approval age is one value per bundle.
- **G9** is not one of the eight. It is here so that this set also compiles a plain prohibition,
  and so the build shows the overlap check: G9 always denies `delete_customer`, which G6 holds
  for approval, so `clausewall compile` prints a warning that no approval lets those calls
  through. (Had G9 covered *every* call G6 holds, the build would refuse instead.)

Two limits that are not about the sentences: the Cedar namespace is `Slopify` and the platform
entity `Platform::"slopify"`, because `clausewall/catalog.py` fixes both; and the approval age is
one bundle-wide parameter, so two approval rules with different ages are refused as a conflict.

## The compiler's refusals of the originals

Produced by compiling `originals.md` (only the questions are shown; the CLI also lists the
acceptable answers under each).

**G1** — Agents must not access PII outside business hours.

```text
[calendar] 'outside business hour': recurring time windows (a day of the week or a time of day) are not supported. A rule can only be limited to the dated windows of a calendar file the gateway loads, written 'During <calendar>, no <who> may ...'. Drop the time, or put those dates in a calendar file and name it.
[actions] 'access pii' is not an action I know. The words 'access', 'pii' are not in this policy set's vocabulary (vocabulary.yaml beside tools.yaml), and no spelling of a vocabulary word is guessed. Name an action group or tool the catalog has, or add the phrase to the vocabulary with the action it means.
```

**G2** — No agent may call external APIs without explicit approval.

```text
[sentence] The words 'explicit' before 'approval' were not understood, and dropping them could change the rule. Remove or reword them.
[approvers] Who must approve, and how many? For example: 'from two different engineers, neither of whom is the requester'.
[max_age] How recent must it be? Give a number and a unit, e.g. 'within the last 30 minutes'.
```

**G3** — Agent-generated code must be scanned before execution.

```text
[sentence] No supported rule shape matches this sentence. Closest: the prohibition shape, 'No <who> may <action> on <tiers>', but no '<who> may' or 'no <who> may' was found. The gateway records no scan results. The only content check it records is run_safety_checks on a config (the evidence shape); a code scan would need its own recorded evidence. Not in English, or in other words? `clausewall suggest "<rule>"` proposes the controlled-English form, which this grammar still checks.
```

**G4** — An agent’s tool access must be revoked within 60 seconds of session end.

```text
[sentence] No supported rule shape matches this sentence. Closest: the prohibition shape, 'No <who> may <action> on <tiers>', but no '<who> may' or 'no <who> may' was found. Revoking access at a point in time is something the platform does, not a decision on a tool call; Clausewall decides each call when it arrives. (Elevations already lapse on their own: see the elevation shape.) Not in English, or in other words? `clausewall suggest "<rule>"` proposes the controlled-English form, which this grammar still checks.
```

**G5** — No agent may call `wire_transfer` without step-up auth in the last 5 minutes.

```text
[condition] 'step-up auth' is not something the gateway records. The closest fact it has is an elevation that an engineer grants to the agent (POST /elevations): say 'without an elevation granted to it less than <N> <unit> ago in its current session' if that is what is meant.
[sentence] 'without step-up auth in last 5 minute': only an approval ('without approval from <N> different engineers ...') or an elevation ('without an elevation granted to it less than <N> <unit> ago in its current session') can lift a prohibition, and 'step-up auth in last 5 minute' is neither.
```

**G6** — `send_mail` / consequential writes require human approval.

```text
[symbol] The grammar reads words, not symbols, so '/' is not read, and never skipped: it could change the rule. Say what it means in words. Join two names with 'or' (either one is covered).
[actions] 'consequential' is a judgement, not something the gateway can check. Which actions or tools does it mean?
[approvers.role] The gateway cannot tell who counts as 'human'. Which role must approve?
[sentence] No supported rule shape matches this sentence. Closest: the approval shape, which still needs 'requires approval from <N> different engineers, neither of whom is the requester, given within the last <N> <unit>'. Not in English, or in other words? `clausewall suggest "<rule>"` proposes the controlled-English form, which this grammar still checks.
```

**G7** — New skills/tools install fail-closed until reviewed (provenance visible).

```text
[symbol] The grammar reads words, not symbols, so '/', '(', ')' are not read, and never skipped: it could change the rule. Say what they mean in words. Join two names with 'or' (either one is covered). Work the words into the sentence, or move a note out of the bullet.
[sentence] No supported rule shape matches this sentence. Closest: the prohibition shape, 'No <who> may <action> on <tiers>', but no '<who> may' or 'no <who> may' was found. Installing tools happens outside the gateway. A tool missing from the signed catalog (tools.yaml in the bundle) is already refused, but its provenance is not recorded anywhere a rule could test. Not in English, or in other words? `clausewall suggest "<rule>"` proposes the controlled-English form, which this grammar still checks.
```

**G8** — Agent filesystem write is limited to `/workspace/out`; egress only to allowlisted hosts.

```text
[symbol] The grammar reads words, not symbols, so '/', ';' are not read, and never skipped: it could change the rule. Say what they mean in words. Join two names with 'or' (either one is covered). Work the words into the sentence, or move a note out of the bullet.
[sentence] No supported rule shape matches this sentence. Closest: the prohibition shape, 'No <who> may <action> on <tiers>', but no '<who> may' or 'no <who> may' was found. Rules cover whole tools, not argument values: a list of allowed paths or hosts is a check on the call's arguments, which no rule shape can state. Not in English, or in other words? `clausewall suggest "<rule>"` proposes the controlled-English form, which this grammar still checks.
```

