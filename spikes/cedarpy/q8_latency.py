"""Q8: latency per authorization call over 1,000 calls (parse-per-call vs pre-parsed handles)."""
import json
import statistics
import time

from cedarpy import Entities, PolicySet, Schema, is_authorized, is_authorized_batch
from _spike import ENTITIES, SCHEMA, check, done, req
from q6_fail_open import evaluate

N = 1000
POL = "\n".join(
    [f'@id("P{i}") forbid(principal, action in Slopify::Action::"Write", resource) '
     f'when {{ resource.tier == "production" && context.now >= datetime("2026-11-{i + 1:02d}T05:00:00Z") '
     f'&& context.now < datetime("2026-11-{i + 2:02d}T05:00:00Z") }};' for i in range(20)]
    + ['@id("P-base") permit(principal, action, resource);',
       '@id("P-2ap") forbid(principal, action == Slopify::Action::"drop_table", resource) '
       'unless { context.fresh_approver_count >= 2 };'])
CTX = {"now": "2026-12-25T02:07:00Z", "freeze_active": False, "fresh_approver_count": 0}
RQ = req("deploy", CTX)


def bench(label, fn, n=N):
    ts = []
    for _ in range(n):
        t = time.perf_counter(); fn(); ts.append((time.perf_counter() - t) * 1e6)
    ts.sort()
    print(f"{label:<46} median {statistics.median(ts):8.1f} us   p95 {ts[int(.95 * n)]:8.1f} us")
    return statistics.median(ts)


print(f"\n--- {N} calls each, 22 policies, 4 entities ---")
ents_json = json.dumps(ENTITIES)
raw = bench("strings parsed every call (policies+schema+ents)", lambda: is_authorized(RQ, POL, ents_json, SCHEMA))
ps, sc = PolicySet.from_str(POL), Schema.from_str(SCHEMA)
en = Entities.from_json_str(ents_json, sc)
pre = bench("pre-parsed PolicySet + Schema + Entities", lambda: is_authorized(RQ, ps, en, sc))
check("pre-parsed decision still correct", is_authorized(RQ, ps, en, sc).allowed)
t = time.perf_counter(); is_authorized_batch([RQ] * N, ps, en, sc)
print(f"{'is_authorized_batch(1000 reqs), per request':<46} {(time.perf_counter() - t) * 1e6 / N:8.1f} us")
full = bench("evaluate() wrapper (re-validates every call)", lambda: evaluate(POL, SCHEMA, dict(RQ, entities=ENTITIES)), 200)
check("pre-parsing is faster than parse-per-call", pre < raw, f"{raw / pre:.1f}x")
done()
