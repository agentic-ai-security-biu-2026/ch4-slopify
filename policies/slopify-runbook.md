# Slopify operations runbook

The platform team's rules, in plain English. One rule per bullet; the bold id is stable.
Clausewall compiles each bullet into an enforced control.

- **P1** — During a declared change freeze, no agent may perform any write action on the production environment.
- **P2** — Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes.
- **P3a** — An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session.
- **P3b** — No configuration may be deployed to production unless that exact configuration passed the safety checks.
- **P4** — An agent may not report an action as completed unless the gateway recorded that action as executed.
