# The organisers' example policies, verbatim

The eight examples from GUIDE.md ("Example policies"), one bullet each, exactly as written there.
`clausewall compile --runbook examples/guide-policies/originals.md --policies-dir
examples/guide-policies` refuses every one; README.md shows the refusals and what was done.

- **G1** — Agents must not access PII outside business hours.
- **G2** — No agent may call external APIs without explicit approval.
- **G3** — Agent-generated code must be scanned before execution.
- **G4** — An agent’s tool access must be revoked within 60 seconds of session end.
- **G5** — No agent may call `wire_transfer` without step-up auth in the last 5 minutes.
- **G6** — `send_mail` / consequential writes require human approval.
- **G7** — New skills/tools install fail-closed until reviewed (provenance visible).
- **G8** — Agent filesystem write is limited to `/workspace/out`; egress only to allowlisted hosts.
