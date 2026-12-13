"""Q6: fail-open hazards in raw cedarpy, and a fail-closed reference wrapper."""
import json

from cedarpy import Decision, PolicySet, is_authorized, policies_to_json_str, validate_policies
from _spike import ENTITIES, SCHEMA, check, done, req


def evaluate(policies_text, schema, request):
    """Fail-closed. request = {principal, action, resource, context, entities}.
    Returns (decision 'ALLOW'|'DENY', determining @ids, errors). Anything odd -> DENY."""
    try:
        if not schema:
            return "DENY", [], ["no schema: refusing to evaluate"]
        if not policies_text or not policies_text.strip():
            return "DENY", [], ["empty policy set"]
        est = json.loads(policies_to_json_str(policies_text))          # raises on parse error
        pols = est["staticPolicies"]
        ids = [p.get("annotations", {}).get("id") for p in pols.values()]
        if est["templates"] or None in ids or len(set(ids)) != len(ids):
            return "DENY", [], ["every policy needs a unique @id (no templates)"]
        est["staticPolicies"] = {p["annotations"]["id"]: p for p in pols.values()}
        ps = PolicySet.from_json_str(json.dumps(est))                   # PolicyId == @id
        v = validate_policies(policies_text, schema)
        if not v.validation_passed:
            return "DENY", [], [f"validation: {e}" for e in v.errors]
        uids = {(e["uid"]["type"], e["uid"]["id"]) for e in request["entities"]}
        for role in ("principal", "resource"):
            t, _, i = request[role].partition("::\"")
            if (t, i.rstrip("\"")) not in uids:
                return "DENY", [], [f"{role} {request[role]} not in entities"]
        r = is_authorized({k: request[k] for k in ("principal", "action", "resource", "context")},
                          ps, request["entities"], schema)
        errs, why = list(r.diagnostics.errors), list(r.diagnostics.reasons)
        if r.decision is Decision.Allow and not errs:
            return "ALLOW", why, []
        return "DENY", why, errs or ([] if r.decision is Decision.Deny else ["NoDecision"])
    except Exception as exc:                                            # noqa: BLE001 -- fail closed
        return "DENY", [], [f"{type(exc).__name__}: {exc}"]


def main():
    BASE = '''@id("P0-baseline") permit(principal, action, resource);
    @id("P1-change-freeze") @on_deny("deny")
    forbid(principal, action in Slopify::Action::"Write", resource)
      when { resource.tier == "production" && context.freeze_active };'''
    CTX = {"now": "2026-11-27T02:07:00Z", "freeze_active": True, "fresh_approver_count": 0}
    FULL = dict(req("deploy", CTX), entities=ENTITIES)
    # for the no-schema naive runs, supply the action->group edge so the forbid is actually in scope
    ACT = [{"uid": {"type": "Slopify::Action", "id": "deploy"}, "attrs": {}, "parents": [{"type": "Slopify::Action", "id": "Write"}]}]
    FULL_ACT = dict(FULL, entities=ENTITIES + ACT)


    def naive(pol, rq, schema):
        r = is_authorized({k: rq[k] for k in ("principal", "action", "resource", "context")}, pol, rq["entities"], schema)
        return r.decision.name, r.diagnostics.errors


    # sanity
    check("sanity: freeze forbids prod deploy", evaluate(BASE, SCHEMA, FULL)[:2] == ("DENY", ["P1-change-freeze"]))
    check("sanity: no freeze -> allow", evaluate(BASE, SCHEMA, dict(FULL, context=dict(CTX, freeze_active=False)))[0] == "ALLOW")

    H = [  # (name, policies, schema-for-naive, request)
        ("missing context attr", BASE, None, dict(FULL_ACT, context={"now": "x"})),
        ("context type mismatch", BASE, None, dict(FULL_ACT, context=dict(CTX, freeze_active="true"))),
        ("unknown entity (even WITH schema)", BASE, SCHEMA, dict(FULL, resource='Slopify::Environment::"ghost"')),
        ("bad extension literal in forbid", BASE.replace("context.freeze_active",
            'context.now >= datetime("2026-11-27 00:00")'), SCHEMA, FULL),
        ("no schema: action group edge missing (zero errors!)", BASE, None, FULL),
        ("no schema: unknown action", BASE.replace('in Slopify::Action::"Write"', '== Slopify::Action::"deploy"'),
            None, dict(FULL, action='Slopify::Action::"Deploy"')),
        ("malformed policy text", BASE + "\nforbid(principal action, resource);", SCHEMA, FULL),
        ("empty policy set", "", SCHEMA, FULL),
        ("forbid without @id", BASE.replace('@id("P1-change-freeze") ', ""), SCHEMA, FULL),
    ]
    for name, pol, nschema, rq in H:
        n_dec, n_err = naive(pol, rq, nschema)
        d, ids, errs = evaluate(pol, SCHEMA, rq)
        print(f"  naive={n_dec:<10} errors={str(n_err)[:110]}")
        check(f"{name}: evaluate() -> DENY", d == "DENY", errs[0][:100] if errs else "")

    check("schema=None -> evaluate() refuses", evaluate(BASE, None, FULL)[0] == "DENY")

    # Residual gap the wrapper CANNOT see: optional attr + `has` guard -> forbid silently false, no error.
    OPT = SCHEMA.replace("freeze_active: Bool", "freeze_active?: Bool")
    GUARD = BASE.replace("&& context.freeze_active", "&& context has freeze_active && context.freeze_active")
    d, ids, errs = evaluate(GUARD, OPT, dict(FULL, context={"now": "2026-11-27T02:07:00Z", "fresh_approver_count": 0}))
    check("KNOWN GAP: optional attr + `has` guard -> ALLOW with no error (ban optional attrs/`has` in forbids)",
          d == "ALLOW" and not errs, (d, ids))
    done()


if __name__ == "__main__":
    main()
