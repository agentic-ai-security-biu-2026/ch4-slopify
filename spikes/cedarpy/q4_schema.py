"""Q4: schema formats, policy validation, request validation, action hierarchy source."""
import json

from cedarpy import Schema, is_authorized, validate_policies
from _spike import ENTITIES, SCHEMA, check, done, req

CTX = {"now": "2026-11-27T02:07:00Z", "freeze_active": True, "fresh_approver_count": 0}
POL = '''
@id("P0") permit(principal, action, resource);
@id("P1") forbid(principal, action in Slopify::Action::"Write", resource is Slopify::Environment)
  when { resource.tier == "production" && context.freeze_active };
'''

# formats: human-readable and JSON are both accepted; Schema handle round-trips
s = Schema.from_str(SCHEMA)
check("human-readable schema parses", "namespace Slopify" in str(s))
json_schema = {"Slopify": {"entityTypes": {"Environment": {"shape": {"type": "Record", "attributes": {
    "tier": {"type": "String"}}}}}, "actions": {"noop": {"appliesTo": {"principalTypes": [], "resourceTypes": []}}}}}
check("JSON schema parses (dict or str)", bool(Schema.from_json_str(json.dumps(json_schema))))

# policy validation
check("valid policy set validates", validate_policies(POL, SCHEMA).validation_passed)
bad = validate_policies('forbid(principal, action == Slopify::Action::"deplo", resource) '
                        'when { resource.teir == "production" && context.freeze_actve };', SCHEMA)
check("typos in action/attr/context caught by validator", not bad.validation_passed, [str(e)[:80] for e in bad.errors])

# request validation happens inside is_authorized when schema= is passed
def run(action, ctx, schema=SCHEMA, ents=ENTITIES, **kw):
    r = is_authorized(req(action, ctx, **kw), POL, ents, schema)
    return r.decision.name, r.diagnostics.reasons, r.diagnostics.errors

check("action in Write via schema hierarchy -> DENY", run("deploy", CTX)[:2] == ("Deny", ["policy1"]))
check("read_logs (in Read) -> ALLOW", run("read_logs", CTX)[0] == "Allow")
d = run("deploy", {"now": "2026-11-27T02:07:00Z", "fresh_approver_count": 0})
check("schema: missing context attr -> NoDecision (request rejected)", d[0] == "NoDecision", d[2])
d = run("deploy", dict(CTX, freeze_active="yes"))
check("schema: wrong context type -> NoDecision", d[0] == "NoDecision", d[2][0][:70])
d = run("deploy", dict(CTX, surprise=1))
check("schema: extra context attr -> NoDecision", d[0] == "NoDecision", d[2])
d = run("nuke", CTX)
check("schema: unknown action -> NoDecision", d[0] == "NoDecision", d[2])
d = run("deploy", CTX, principal='Slopify::Environment::"prod"')
check("schema: wrong principal type -> NoDecision", d[0] == "NoDecision", d[2])

# hierarchy source: without schema the action->group edge is simply absent (silent!)
d = run("deploy", CTX, schema=None)
check("NO schema, no action entities: forbid silently misses -> ALLOW, zero errors", d == ("Allow", ["policy0"], []), d)
act = [{"uid": {"type": "Slopify::Action", "id": "deploy"}, "attrs": {},
        "parents": [{"type": "Slopify::Action", "id": "Write"}]}]
d = run("deploy", CTX, schema=None, ents=ENTITIES + act)
check("NO schema, action entity passed with parent -> DENY", d[0] == "Deny", d)
done()
