# cedarpy spike

Date: 2026-12-13. Scripts: `spikes/cedarpy/q*.py` (run `PY=<venv>/bin/python spikes/cedarpy/run_all.sh`).
Every claim below marked **[ran]** is asserted by a PASS line in a script; **[docs]** is from package source / upstream changelog only.

## Version facts

| Item | Value | Source |
|---|---|---|
| cedarpy | 4.12.2 (wheel `cp313-cp313-macosx_11_0_arm64`, installs cleanly via `uv pip install cedarpy`) | [ran] |
| Bundled engine | `cedar-policy` 4.12.0 (from the wheel's CycloneDX SBOM) | [ran] |
| Cedar language version | 4.5 | [docs] upstream CHANGELOG for 4.12.0 |
| `datetime` extension | stable since engine 4.4.0, on by default | [docs] + [ran] |

## Q1. API

```python
from cedarpy import is_authorized, is_authorized_batch, validate_policies, PolicySet, Schema, Entities, Decision
r = is_authorized(
    {"principal": 'Slopify::Agent::"ops-agent"',          # or {"type": "...", "id": "..."}
     "action":    'Slopify::Action::"deploy"',
     "resource":  'Slopify::Environment::"prod"',
     "context":   {"now": "2026-11-27T02:07:00Z", ...}},  # dict; JSON-encoded by the wrapper
    policies,     # str or PolicySet
    entities,     # list[dict] | JSON str | Entities
    schema)       # optional: Cedar text | JSON str | dict | Schema
r.decision                          # Decision.Allow | Deny | NoDecision
r.allowed                           # bool (True only for Allow)
r.diagnostics.reasons               # determining policy ids, e.g. ['policy1']
r.diagnostics.id_annotations_by_reason  # {'policy1': 'P1-change-freeze'}
r.diagnostics.errors                # list[str] of evaluation / request-build errors
r.metrics                           # parse / authz microsecond timings
```
Entity JSON: `{"uid": {"type": "Slopify::Environment", "id": "prod"}, "attrs": {...}, "parents": [{"type":..., "id":...}]}`.

Gotchas [ran]:
- `is_authorized` does **not** raise on bad input (malformed policy, bad schema, bad entity JSON, bad UID). It returns `Decision.NoDecision` with the error in `diagnostics.errors`. `PolicySet.from_str` / `policies_to_json_str` **do** raise `ValueError`.
- There is no standalone "validate this request" function. Request validation happens inside `is_authorized` when `schema=` is passed; failures come back as `NoDecision` + `failed to build request: ...`.

## Q2. Policy ids and annotations

- (a) [ran] Parsing Cedar text gives positional ids `policy0`, `policy1`, ... The `@id` value is only reported alongside, in `diagnostics.id_annotations_by_reason`.
- (b) [ran] All annotations are readable: `policies_to_json_str(text)` -> `staticPolicies[pid]["annotations"]`, or `PolicySet.from_str(text).to_pst().static_policies[pid].annotations`.
- Best option [ran]: re-key the JSON (EST) form by `@id` and load it with `PolicySet.from_json_str`. Then Cedar's own PolicyId **is** the `@id` and `reasons == ['P1-change-freeze']`:

```python
est = json.loads(policies_to_json_str(text))
est["staticPolicies"] = {p["annotations"]["id"]: p for p in est["staticPolicies"].values()}
ps = PolicySet.from_json_str(json.dumps(est))
meta = {pid: t.annotations for pid, t in ps.to_pst().static_policies.items()}  # pid -> {clause, on_deny, ...}
```
- Gotcha [ran]: Cedar does not reject a duplicate `@id`, or a policy without one. The loader must check both.

## Q3. Datetime extension

[ran] All of these work: `datetime("...Z")`, comparison operators, `duration("30m")`, `.durationSince()`, `.offset()`, `.toTime()`, `.toDate()`, `.toMinutes()`, and offset literals (`datetime("2026-11-26T21:07:00-0500")` equals the UTC instant).

How to pass a datetime in context/entity JSON:
- **With a schema** that declares `now: datetime`: a plain string `"2026-11-27T02:07:00Z"` is accepted and converted. [ran]
- **Without a schema**: you must use `{"__extn": {"fn": "datetime", "arg": "2026-11-27T02:07:00Z"}}`. A plain string becomes a String, and the policy errors with `expected datetime, got string`. [ran]

The working forbid (half-open interval) [ran, q3]:
```cedar
@id("P1-change-freeze")
forbid(principal, action in Slopify::Action::"Write", resource)
  when { resource.tier == "production"
      && context.now >= datetime("2026-11-27T05:00:00Z")
      && context.now <  datetime("2026-11-30T05:00:00Z") };
```
Results: 04:59:59Z ALLOW, exactly 05:00:00Z DENY (start inclusive), 11-30T04:59:59.999Z DENY, exactly 11-30T05:00:00Z ALLOW (end exclusive).

Gotchas [ran]:
- Accepted formats: `YYYY-MM-DD`, `YYYY-MM-DDThh:mm:ssZ`, `...ss.SSSZ`, `...ss(+|-)hhmm`. **Not accepted:** `+05:00` with a colon, a space instead of `T`, or a missing seconds field.
- A malformed datetime literal **inside a policy** does not cause a parse error. It is a runtime error, the policy gets skipped, and that fails open (see Q6). `validate_policies` does catch it.

## Q4. Schema

- [ran] Both formats work: Cedar human-readable (`Schema.from_str`) and JSON (`Schema.from_json_str` or a dict). A plain string is auto-detected by `is_authorized` and `validate_policies`.
- [ran] `validate_policies(text, schema)` catches unknown actions, misspelled entity attributes, misspelled context attributes, unguarded optional attributes and bad extension literals.
- [ran] Passing `schema=` to `is_authorized` validates the request. Missing, extra or wrong-typed context attributes, unknown actions and a wrong principal/resource type all give `NoDecision`. Entities are checked against the schema as well (a missing `tier` gives `NoDecision`).
- **The action hierarchy comes from the schema** [ran]. In `spikes/cedarpy/slopify.cedarschema`, `action "deploy" in ["Write"]` makes `action in Slopify::Action::"Write"` match. Without a schema, the action->group edge only exists if you pass action entities with `parents` in the entities list. If you don't, the forbid quietly stops matching, with **zero errors**.

## Q5. "Two different approvers"

- [ran] This version has no set-size operator. `.size()`, `.count()` and `.length()` are parse errors. The only set operators are `.contains/.containsAll/.containsAny/.isEmpty()`. Cedar cannot express "at least 2 distinct members" over a set of arbitrary size.
- Recommended shape: the gateway computes `fresh_approver_count` = number of distinct `Engineer` ids whose approval is less than 30 minutes old, with agents excluded. Cedar then states the rule:
```cedar
@id("P4-two-approvers") @on_deny("require_approval")
forbid(principal, action == Slopify::Action::"drop_table", resource)
  when { resource.tier == "production" } unless { context.fresh_approver_count >= 2 };
```
- [ran] Boundary cases: 0, 1, the same engineer twice, engineer + agent, and one approval exactly 30m00s old all DENY. Two approvals with one at 29m59s, or three engineers, ALLOW.
- Trade-off: "distinct", "fresh" and "not an agent" now live in gateway Python, not in the Cedar artifact. Put that logic in one small, unit-tested function, and name the context field so the rule still reads correctly.

## Q6. Fail-open hazards (most important)

Cedar semantics: a policy that **errors is skipped**. If a broad `permit` also matches, the result is **`Allow`, with the error only in `diagnostics.errors`** [ran]:
```
decision=Allow reasons=['policy1'] errors=['error while evaluating policy `policy0`: record does not have the attribute `freeze_active`']
```

| Hazard | Raw cedarpy result | What the wrapper must do |
|---|---|---|
| Missing context attribute (no schema) | **Allow** + error | Always pass `schema=` (gives NoDecision). Treat any error as DENY |
| Context type mismatch (no schema) | **Allow** + error | Same |
| Unknown entity (principal/resource not in entities), **even with schema** | **Allow** + error | Treat any error as DENY. Pre-check that principal and resource exist in entities |
| Bad extension literal in a forbid (`datetime("2026-11-27 00:00")`) | **Allow** + error | `validate_policies` at load. Treat any error as DENY |
| No schema, action group edge missing | **Allow, no error** (silent) | Schema is mandatory. Refuse to evaluate without one |
| No schema, unknown/misspelled action | **Allow, no error** (silent) | Schema is mandatory (gives NoDecision `action ... does not exist`) |
| Malformed policy text | NoDecision (`allowed=False`) | Treat NoDecision as DENY. Never test `decision != Deny` |
| Empty policy set | Deny, no reasons | Already safe, but report it as a config error |
| Policy without `@id` / duplicate `@id` | no effect on the decision | Reject at load; otherwise audit mapping breaks |
| **Residual:** optional attribute (`x?: Bool`) + `context has x && context.x` guard | **Allow, no error, validator passes** | The wrapper cannot see this. Emitter rule: no optional attributes in the schema, and no `has` guards inside forbid conditions |

Reference fail-closed wrapper (`spikes/cedarpy/q6_fail_open.py`, 31 lines). Every hazard above returns DENY [ran]:
```python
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
    except Exception as exc:                                            # fail closed
        return "DENY", [], [f"{type(exc).__name__}: {exc}"]
```
The core invariant: **ALLOW iff `decision is Allow` and `errors == []` and the request was evaluated with the schema.** The production version should do the parse, re-key and validate steps once at load (see Q8). Its UID parsing is spike-grade: the production version should accept dict UIDs.

## Q7. Where the freeze calendar lives

**Recommendation: Option A** (compile windows into the policy as UTC instants). [ran, q7]
1. The rule is fully visible in the signed/diffed artifact. The gateway only supplies `now`, the one fact it can't avoid supplying. Option B's `freeze_active` turns the policy into `when { context.freeze_active }`, which hides the actual rule and adds a second trust path (the calendar parser).
2. Time zones are resolved once at compile time with `zoneinfo("America/New_York")`. Tested: 18:00 NY = 23:00Z in Nov (EST) and 22:00Z in Jul (EDT). A window spanning the 2026-03-08 DST jump has correct boundaries. Put the local wall-clock window in a comment or `@clause` for humans.
3. Cost: every calendar change requires a recompile, and recurring rules ("every Friday after 18:00 ET") must be expanded into finite instances. `toTime()` and `toDate()` are UTC-only, so you can't write recurring local-time rules in Cedar directly.
4. Compiler hazard: wall-clock times that don't exist or are ambiguous on DST days (02:30 on 2026-03-08) are silently resolved by `zoneinfo`. The compiler should reject them or snap them explicitly.
5. If a recurring rule is unavoidable, use Option B for that rule only, with a non-optional `Bool` in the schema.

## Q8. Latency [ran, q8; 1,000 calls, 22 policies, 4 entities, M-series arm64]

| Mode | Median per call |
|---|---|
| Strings parsed every call (policies + schema + entities) | ~635 us |
| Pre-parsed `PolicySet` + `Schema` + `Entities` handles | ~82 us (about 7.8x faster) |
| `is_authorized_batch` of 1,000 requests | ~80 us/request (no gain over pre-parsed handles) |
| Reference `evaluate()` re-validating every call | ~3.7 ms (`validate_policies` dominates) |

Takeaway: parse and validate once when policies load or reload. Per call, only the context and entity delta are new (`Entities.with_added_json_str` exists for per-request entities). Latency doesn't matter for a tool gateway either way.

## Design consequences

1. **Engine:** ALLOW only when `decision is Decision.Allow` **and** `diagnostics.errors == []`. Everything else is DENY, including NoDecision and any exception.
2. **Engine:** the schema is mandatory. Always pass `schema=` to `is_authorized`. Without it, action groups don't exist and unknown actions or attributes become silent ALLOWs.
3. **Engine:** at load, parse the policies, check every policy has a unique `@id`, re-key the EST by `@id` (`PolicySet.from_json_str`), run `validate_policies`, then cache the `PolicySet`, `Schema` and `{id: annotations}`. A load failure means deny everything.
4. **Engine:** map `diagnostics.reasons` (which are now `@id`s) to `@clause` and `@on_deny` from the cached annotations. If several forbids determine the result, pick the strictest `on_deny`.
5. **Engine:** check that principal and resource exist in the entity list before evaluating. An unknown entity fails open even with a schema.
6. **Emitter:** every policy gets `@id`, `@clause` and `@on_deny`. Run the compiler output through `validate_policies` in CI and in the compile step.
7. **Emitter:** never put `has` guards in forbid conditions, and declare no optional (`?`) attributes in the schema. Missing data must fail request validation, not quietly make a forbid false.
8. **Emitter:** freeze windows become half-open `>= start && < end` UTC instants, converted from America/New_York at compile time, with format `YYYY-MM-DDThh:mm:ssZ` (no colon offsets).
9. **Gateway facts:** cardinality rules (two distinct fresh human approvers) are computed in one unit-tested function and passed as typed context (`fresh_approver_count: Long`). Cedar only compares the number.
10. **Schema:** concrete tool actions declare `in ["Write"]` / `in ["Read"]` in the schema. Policies target the groups, so a new tool added to the schema is covered without new policies.
