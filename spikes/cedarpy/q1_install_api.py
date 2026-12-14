"""Q1: install facts + the authorization API shape."""
import importlib.metadata as md
import platform
import sys

import cedarpy
from cedarpy import AuthzResult, Decision, is_authorized
from _spike import ENTITIES, SCHEMA, check, done, req

print("python  :", sys.version.split()[0], platform.machine())
print("cedarpy :", md.version("cedarpy"))
print("public  :", sorted(n for n in dir(cedarpy) if not n.startswith("_")))

POLICIES = '''
@id("P0-baseline") permit(principal, action, resource);
@id("P1-prod-writes") forbid(principal, action in Slopify::Action::"Write", resource)
  when { resource.tier == "production" };
'''
ctx = {"now": "2026-11-27T02:07:00Z", "freeze_active": False, "fresh_approver_count": 0}

# request: principal/action/resource as Cedar UID strings (or {"type","id"} dicts); context as a dict.
r: AuthzResult = is_authorized(req("deploy", ctx), POLICIES, ENTITIES, schema=SCHEMA)
print("raw     :", {k: v for k, v in r._authz_resp.items() if k != "metrics"})
check("decision is an Enum", r.decision is Decision.Deny)
check("allowed is a bool", r.allowed is False)
check("diagnostics.reasons = determining policy ids", r.diagnostics.reasons == ["policy1"], r.diagnostics.reasons)
check("diagnostics.id_annotations_by_reason maps to @id",
      r.diagnostics.id_annotations_by_reason == {"policy1": "P1-prod-writes"})
check("diagnostics.errors is a list of strings", r.diagnostics.errors == [])
check("metrics expose parse/authz timings", "authz_duration_micros" in r.metrics, sorted(r.metrics))

r2 = is_authorized(req("deploy", ctx, resource={"type": "Slopify::Environment", "id": "staging"}),
                   POLICIES, ENTITIES, schema=SCHEMA)
check("dict-form UID accepted, staging deploy allowed by P0", r2.allowed and r2.diagnostics.reasons == ["policy0"])
done()
