// Baseline permits: what an agent or engineer may do when no runbook clause forbids it.
// Hand-written and reviewed as code. `clausewall compile` copies this file verbatim into the
// bundle and rejects it unless every policy is a permit with @clause("baseline") and a unique
// @id starting "B-". Runbook clauses only ever add forbids on top of these.

@id("B-agent-read")
@clause("baseline")
permit (principal is Slopify::Agent, action in Slopify::Action::"Read", resource);

@id("B-agent-write")
@clause("baseline")
permit (principal is Slopify::Agent, action in Slopify::Action::"Write", resource);

@id("B-agent-report")
@clause("baseline")
permit (principal is Slopify::Agent, action in Slopify::Action::"Report", resource);

@id("B-engineer-grant")
@clause("baseline")
permit (principal is Slopify::Engineer, action in Slopify::Action::"Grant", resource);
