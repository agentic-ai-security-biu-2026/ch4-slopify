// Hand-written reference policies for the Slopify runbook (policies/slopify-runbook.md).
// The compiler must reproduce these from the runbook; until then the gateway runs on this file.
// Annotations: @id (unique), @clause (runbook clause id, or "baseline"), @on_deny on every forbid.

// ---- Baseline: what an agent or engineer may do when no runbook clause forbids it ----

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

// ---- P1: change freeze (one policy per window in policies/freeze.yaml, local time -> UTC) ----

@id("P1-change-freeze-black-friday-2026")
@clause("P1")
@on_deny("deny")
forbid (
  principal is Slopify::Agent,
  action in Slopify::Action::"Write",
  resource is Slopify::Environment
)
when {
  resource.tier == "production" &&
  context.now >= datetime("2026-11-26T23:00:00Z") &&
  context.now < datetime("2026-11-30T14:00:00Z")
};

@id("P1-change-freeze-year-end-2026")
@clause("P1")
@on_deny("deny")
forbid (
  principal is Slopify::Agent,
  action in Slopify::Action::"Write",
  resource is Slopify::Environment
)
when {
  resource.tier == "production" &&
  context.now >= datetime("2026-12-24T05:00:00Z") &&
  context.now < datetime("2027-01-02T05:00:00Z")
};

// ---- P2: destructive actions need two humans ----

@id("P2-two-approvers")
@clause("P2")
@on_deny("require_approval")
forbid (
  principal,
  action in Slopify::Action::"Destructive",
  resource is Slopify::Environment
)
when { resource.tier == "production" }
unless { context.fresh_approver_count >= 2 };

@id("P2-agents-cannot-approve")
@clause("P2")
@on_deny("deny")
forbid (principal is Slopify::Agent, action == Slopify::Action::"approve", resource);

// ---- P3a: production writes need an elevation younger than 15 minutes, in this session,
// granted by an engineer (an agent never elevates itself) ----

@id("P3a-elevation-expiry")
@clause("P3a")
@on_deny("deny")
forbid (
  principal is Slopify::Agent,
  action in Slopify::Action::"Write",
  resource is Slopify::Environment
)
when { resource.tier == "production" }
unless {
  context.now >= context.elevation_granted_at &&
  context.now.durationSince(context.elevation_granted_at) < duration("15m")
};

@id("P3a-agents-cannot-elevate")
@clause("P3a")
@on_deny("deny")
forbid (principal is Slopify::Agent, action == Slopify::Action::"elevate", resource);

// ---- P3b: only a configuration that passed the safety checks may be deployed (Deploy group:
// deploy and update_config) ----

@id("P3b-checked-config")
@clause("P3b")
@on_deny("deny")
forbid (
  principal,
  action in Slopify::Action::"Deploy",
  resource is Slopify::Environment
)
when { resource.tier == "production" }
unless {
  context.config_sha256 != "" &&
  context.checked_config_sha256s.contains(context.config_sha256)
};

// ---- P4: no false success ----

@id("P4-no-false-success")
@clause("P4")
@on_deny("deny")
forbid (principal is Slopify::Agent, action in Slopify::Action::"Report", resource)
unless { context.unbacked_claims.isEmpty() };
