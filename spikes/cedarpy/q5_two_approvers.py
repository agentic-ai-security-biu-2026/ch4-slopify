"""Q5: 'two different fresh non-agent approvers' -- what Cedar can and cannot say."""
from cedarpy import is_authorized
from _spike import ENTITIES, SCHEMA, check, done, req

SIMPLE = {"principal": 'A::"a"', "action": 'A::"b"', "resource": 'A::"c"', "context": {}}
for op in ["size", "count", "length"]:
    r = is_authorized(SIMPLE, f'permit(principal, action, resource) when {{ [1,2].{op}() >= 2 }};', [])
    check(f"no set-size operator: .{op}() is a parse error", r.decision.name == "NoDecision", r.diagnostics.errors)
r = is_authorized(SIMPLE, 'permit(principal, action, resource) when { ![1].isEmpty() };', [])
check(".isEmpty() exists (only emptiness, not cardinality)", r.allowed)

# Gateway computes the fact; Cedar states the rule.
POL = '''
@id("P0") permit(principal, action, resource);
@id("P4-two-approvers")
@on_deny("require_approval")
forbid(principal, action == Slopify::Action::"drop_table", resource)
  when { resource.tier == "production" }
  unless { context.fresh_approver_count >= 2 };
'''


def fresh_approver_count(approvals, now_epoch, max_age_s=1800):
    """Distinct Engineer ids with an approval younger than 30 min. Agents never count."""
    return len({a["by"] for a in approvals
                if a["by_type"] == "Engineer" and 0 <= now_epoch - a["at"] < max_age_s})


NOW = 1_000_000
A = lambda by, age, t="Engineer": {"by": by, "by_type": t, "at": NOW - age}
cases = [("no approvals", [], False),
         ("1 engineer", [A("eng-1", 60)], False),
         ("same engineer twice", [A("eng-1", 60), A("eng-1", 30)], False),
         ("engineer + agent", [A("eng-1", 60), A("ops-agent", 30, "Agent")], False),
         ("2 engineers, one 30m00s old", [A("eng-1", 60), A("eng-2", 1800)], False),
         ("2 engineers, one 29m59s old", [A("eng-1", 60), A("eng-2", 1799)], True),
         ("3 engineers", [A("eng-1", 1), A("eng-2", 2), A("eng-3", 3)], True)]
for name, approvals, want in cases:
    n = fresh_approver_count(approvals, NOW)
    ctx = {"now": "2026-11-27T02:07:00Z", "freeze_active": False, "fresh_approver_count": n}
    r = is_authorized(req("drop_table", ctx), POL, ENTITIES, SCHEMA)
    check(f"{name} (count={n}) -> {'ALLOW' if want else 'DENY'}", r.allowed == want and not r.diagnostics.errors,
          r.diagnostics.reasons)
done()
