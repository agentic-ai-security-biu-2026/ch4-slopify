"""Q2: does @id become the reported policy id? Can annotations be read back?"""
import json

from cedarpy import PolicySet, is_authorized, policies_to_json_str
from _spike import ENTITIES, SCHEMA, check, done, req

TEXT = '''
@id("P0-baseline")
permit(principal, action, resource);

@id("P1-change-freeze")
@clause("policies/slopify-runbook.md:7")
@on_deny("require_approval")
forbid(principal, action in Slopify::Action::"Write", resource)
  when { resource.tier == "production" && context.freeze_active };
'''
CTX = {"now": "2026-11-27T02:07:00Z", "freeze_active": True, "fresh_approver_count": 0}

# (a) text parse: ids are positional, @id is only mapped alongside
r = is_authorized(req("deploy", CTX), TEXT, ENTITIES, SCHEMA)
check("(a) text parse reports positional id", r.diagnostics.reasons == ["policy1"], r.diagnostics.reasons)
check("(a) @id available via id_annotations_by_reason",
      r.diagnostics.id_annotations_by_reason == {"policy1": "P1-change-freeze"})

# (b1) annotations readable via policies_to_json_str (EST JSON)
est = json.loads(policies_to_json_str(TEXT))
ann = {pid: p.get("annotations", {}) for pid, p in est["staticPolicies"].items()}
check("(b) EST JSON exposes all annotations", ann["policy1"] == {
    "id": "P1-change-freeze", "clause": "policies/slopify-runbook.md:7", "on_deny": "require_approval"}, ann["policy1"])

# (b2) ... and via the typed PST
pst = PolicySet.from_str(TEXT).to_pst()
check("(b) PST exposes annotations", pst.static_policies["policy1"].annotations["on_deny"] == "require_approval")

# Recommended: re-key the EST by @id so Cedar's own PolicyId IS the @id
est["staticPolicies"] = {p["annotations"]["id"]: p for p in est["staticPolicies"].values()}
ps = PolicySet.from_json_str(json.dumps(est))
r = is_authorized(req("deploy", CTX), ps, ENTITIES, SCHEMA)
check("re-keyed EST: reasons carry the @id directly", r.diagnostics.reasons == ["P1-change-freeze"], r.diagnostics.reasons)
meta = {pid: t.annotations for pid, t in ps.to_pst().static_policies.items()}
determining = r.diagnostics.reasons[0]
check("gateway lookup: determining id -> clause + on_deny",
      (meta[determining]["clause"], meta[determining]["on_deny"]) ==
      ("policies/slopify-runbook.md:7", "require_approval"))

# duplicate @id is NOT rejected by Cedar (inert annotation) -> emitter/loader must check
dup = TEXT + '\n@id("P1-change-freeze") permit(principal, action, resource);'
dup_ids = [p["annotations"].get("id") for p in json.loads(policies_to_json_str(dup))["staticPolicies"].values()]
check("duplicate @id parses fine (so loader must reject it)", len(dup_ids) != len(set(dup_ids)), dup_ids)
done()
