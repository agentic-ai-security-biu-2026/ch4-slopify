"""Q7: Option A -- compile America/New_York freeze windows into UTC Cedar instants at compile time."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from cedarpy import is_authorized, validate_policies
from _spike import ENTITIES, SCHEMA, check, done, req

NY = ZoneInfo("America/New_York")


def cedar_instant(local_iso: str) -> str:
    """'2026-11-26T18:00' (wall clock, New York) -> '2026-11-26T23:00:00Z'."""
    dt = datetime.fromisoformat(local_iso).replace(tzinfo=NY).astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def emit_freeze(pid, clause, windows):
    ranges = " || ".join(f'(context.now >= datetime("{cedar_instant(a)}") && context.now < datetime("{cedar_instant(b)}"))'
                         for a, b in windows)
    return (f'@id("{pid}")\n@clause("{clause}")\n@on_deny("deny")\n'
            f'forbid(principal, action in Slopify::Action::"Write", resource)\n'
            f'  when {{ resource.tier == "production" && ({ranges}) }};')


check("EST offset (Nov): 18:00 NY == 23:00Z", cedar_instant("2026-11-26T18:00") == "2026-11-26T23:00:00Z")
check("EDT offset (Jul): 18:00 NY == 22:00Z", cedar_instant("2026-07-02T18:00") == "2026-07-02T22:00:00Z")
WINDOWS = [("2026-11-26T18:00", "2026-11-30T09:00"),   # Thanksgiving freeze
           ("2026-03-07T22:00", "2026-03-08T06:00")]   # spans the DST jump (02:00 -> 03:00)
POL = emit_freeze("P1-change-freeze", "policies/slopify-runbook.md:7", WINDOWS) + \
    '\n@id("P0") permit(principal, action, resource);'
print(POL)
check("emitted policy validates", validate_policies(POL, SCHEMA).validation_passed)
for now, want in [("2026-11-26T22:59:59Z", True), ("2026-11-26T23:00:00Z", False),
                  ("2026-11-30T13:59:59Z", False), ("2026-11-30T14:00:00Z", True),
                  ("2026-03-08T02:59:59Z", True), ("2026-03-08T03:00:00Z", False),  # 22:00 EST = 03:00Z
                  ("2026-03-08T09:59:59Z", False), ("2026-03-08T10:00:00Z", True)]:  # 06:00 EDT = 10:00Z
    r = is_authorized(req("deploy", {"now": now, "freeze_active": False, "fresh_approver_count": 0}),
                      POL, ENTITIES, SCHEMA)
    check(f"now={now} -> {'ALLOW' if want else 'DENY'}", r.allowed == want and not r.diagnostics.errors)
done()
