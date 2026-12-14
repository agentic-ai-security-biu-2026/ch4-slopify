// Baseline permits of the organisers' examples: the agent may call every tool unless a runbook
// clause forbids it; engineers only approve and elevate. Same rules as policies/baseline.cedar.
// (The Cedar namespace is Slopify because clausewall/catalog.py fixes it; see README.md.)

@id("B-agent-tools")
@clause("baseline")
permit (
  principal is Slopify::Agent,
  action in [
    Slopify::Action::"Read",
    Slopify::Action::"CustomerWrite",
    Slopify::Action::"Mail",
    Slopify::Action::"Payment",
    Slopify::Action::"External"
  ],
  resource
);

@id("B-engineer-grant")
@clause("baseline")
permit (principal is Slopify::Engineer, action in Slopify::Action::"Grant", resource);
