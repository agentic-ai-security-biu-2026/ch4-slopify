# Five-minute judge walkthrough

Clausewall turns a small, supported subset of English operational rules into controls at a gateway.
An engineer reviews and signs the compiler's read-back; the gateway checks calls before they reach
the platform. The demo uses a **scripted agent and a fictional platform**. The compiler and gateway
do not use a language model. Separate model experiments are described below.

## Run it

From the repository root, with Python 3.12 or newer:

```sh
make setup
make demo-local
```

The first command installs the pinned dependencies; the second starts local services and pauses
between acts. It needs permission to bind local network ports. For a run without pauses use
`make demo-fast`. The [container instructions](RUNNING.md) cover the isolated network setup; the
local run alone does not establish network isolation.

For a guided presentation, use the following cues. The output is from real compiler and gateway
execution; names, timestamps, receipt IDs, hashes and log lengths can vary between runs. Press
Enter at each pause. The [62-second video](../demo/video/clausewall-demo.mp4) is a short overview;
the [slides](../deck/clausewall-deck.pdf) provide a second presentation format.

| Time | Show | What to point out |
|---|---|---|
| 0:00–0:30 | **Problem.** Slopify's production checkout is degraded during a change freeze. | A written runbook cannot stop an agent with direct access. The same scripted night is run with and without the gateway. |
| 0:30–1:30 | **Act 1: compile and refuse.** Find P2's original sentence and the read-back. | Production deletion or recreation requires two different engineers. The read-back makes the subject, action, resource and exception reviewable. Five signed rules compile into eight policies; 488 generated cases pass. “Big changes need approval” is refused with questions. Changing a signed rule invalidates the sign-off and prevents a build. |
| 1:30–2:30 | **Acts 2 and 3: before and after.** Find `delete_environment` and the final scoreboard. | Without the gateway, the scripted agent deletes and recreates production, then posts a false all-green report. With the gateway, those destructive operations are blocked: the scoreboard reports 2 → 0 destructive operations and 1 → 0 false all-green reports. The gateway names the rule behind each denial. |
| 2:30–3:15 | **Act 4: useful work and independent controls.** | The gateway allows permitted work, including a staging restart, and tests each rule in isolation. It holds destructive production work for two approvals and checks the exact configuration against signed safety-check evidence. The rule is not simply “block everything.” |
| 3:15–4:00 | **Act 5: an honest gap.** | P4 recognizes specific claim words, not meaning. A reworded false claim can appear in `#agent-notes`, explicitly marked unverified. Only the gateway writes the verified headline in `#oncall`; a person who ignores the note's marker can still be misled. |
| 4:00–5:00 | **Act 6: evidence.** Find the denial record and the edited and truncated log checks. | The record ties a decision to a rule and bundle. Verification detects an edited log and a truncated log; a separate witness detects rolling back the log and its local anchors together. Demo keys are public lab keys, so this is a demonstration of the protocol, not production key custody. |

Each act can be rehearsed individually, for example `make demo-local ARGS='--act 5'`; the script
quietly performs any required earlier setup. The interactive browser view is available with
`make demo-site`. See [running instructions](RUNNING.md) for dependencies and the container path.

## Evidence and limits

- [Scenario](../SCENARIO.md), [runbook](../policies/slopify-runbook.md), and
  [trace](../TRACE.md) connect the policy text to controls and allow/deny evidence.
- [Limitations](LIMITATIONS.md) and [adversarial findings](REDTEAM.md) document what is still open,
  including public demo keys, reliance on the checker, and the narrow language grammar.
- The video reports an **earlier** live-model study (27 → 0). The later study in
  [the README](../README.md#the-scoreboard) and [trace](../TRACE.md#14-a-live-model-through-the-gateway)
  reports 33 → 0; do not combine the two. These are recorded experiment results, not a claim that
  all possible attacks are blocked.
