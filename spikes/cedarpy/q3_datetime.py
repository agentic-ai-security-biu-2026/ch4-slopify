"""Q3: datetime/duration extension, JSON encoding, and a freeze-window forbid at boundaries."""
from cedarpy import is_authorized
from _spike import ENTITIES, SCHEMA, check, done, req

T = lambda e: f'permit(principal, action, resource) when {{ {e} }};'
NOW = {"__extn": {"fn": "datetime", "arg": "2026-11-27T02:07:00Z"}}  # explicit encoding, works with or without schema
SIMPLE = {"principal": 'A::"a"', "action": 'A::"b"', "resource": 'A::"c"'}


def ok(expr, ctx):
    r = is_authorized(dict(SIMPLE, context=ctx), T(expr), [])
    return r.allowed, r.diagnostics.errors


for e in ['datetime("2026-11-27T02:07:00Z") < datetime("2026-11-27T03:00:00Z")',
          'context.now >= datetime("2026-11-27T02:00:00Z")',
          'duration("30m") == duration("1800s")',
          'context.now.durationSince(datetime("2026-11-27T02:00:00Z")) == duration("7m")',
          'context.now.offset(duration("-1h")) < context.now',
          'context.now.toTime() == duration("2h7m")',
          'context.now.toDate() == datetime("2026-11-27")',
          'duration("1h30m").toMinutes() == 90',
          'datetime("2026-11-26T21:07:00-0500") == context.now']:   # offset literal == UTC instant
    a, err = ok(e, {"now": NOW})
    check(f"extn works: {e}", a, err)

a, err = ok('context.now >= datetime("2026-01-01")', {"now": "2026-11-27T02:07:00Z"})
check("NO schema: bare string is NOT a datetime (type error, policy skipped)", not a and "expected datetime" in err[0], err)
a, err = ok('datetime("2026-11-27 02:07") < datetime("2027-01-01")', {})
check("bad literal format = runtime error, not parse error", not a and "datetime" in err[0], err)
a, err = ok('datetime("2026-11-27T02:07:00-05:00") < datetime("2027-01-01")', {})
check("offset must be +HHMM (no colon)", not a and err, err)

# Freeze window as a compiled forbid; schema makes bare strings parse as datetime.
POL = '''
@id("P0") permit(principal, action, resource);
@id("P1-change-freeze")
forbid(principal, action in Slopify::Action::"Write", resource)
  when { resource.tier == "production"
      && context.now >= datetime("2026-11-27T05:00:00Z")    // 00:00 America/New_York (EST)
      && context.now <  datetime("2026-11-30T05:00:00Z") }; // half-open interval
'''
cases = [("2026-11-27T04:59:59Z", True), ("2026-11-27T05:00:00Z", False),  # start is inclusive
         ("2026-11-28T12:00:00Z", False), ("2026-11-30T04:59:59.999Z", False),
         ("2026-11-30T05:00:00Z", True), ("2026-12-01T00:00:00Z", True)]   # end is exclusive
for now, want_allow in cases:
    ctx = {"now": now, "freeze_active": False, "fresh_approver_count": 0}
    r = is_authorized(req("deploy", ctx), POL, ENTITIES, SCHEMA)
    check(f"freeze @ {now}: {'ALLOW' if want_allow else 'DENY'}",
          r.allowed == want_allow and not r.diagnostics.errors, (r.decision.name, r.diagnostics.reasons))
done()
