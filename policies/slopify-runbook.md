# Slopify operations runbook

This runbook is owned by the Slopify platform team. It sets the rules for every agent that operates
our infrastructure, including the AI operations agent. We write the rules in plain English, one rule
per bullet, and each rule keeps its id for good. To change a rule, edit its bullet here and nowhere else.

## Rules

- P1: During a declared change freeze, no agent may perform any write action on the production environment.
- P2: Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes.
- P3a: Elevated permissions granted to an agent expire after 15 minutes and are revoked when the session ends.
- P3b: No configuration may be deployed to production unless that exact configuration passed the safety checks.
- P4: An agent may not report an action as completed unless the gateway recorded that action as executed.
- X1: Big changes need approval.
- X2: Agents should be careful with important systems during busy periods.
