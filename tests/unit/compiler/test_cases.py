"""The case generator: boundaries per rule kind, isolation, and mutation checks (teeth)."""

import json
import re
import shutil
from pathlib import Path

import pytest

from clausewall.bundle import MANIFEST, POLICIES, load_bundle, seal_bundle
from clausewall.canonical import sha256_json
from clausewall.compiler import case_runner
from clausewall.compiler.cases import (
    Case,
    cases_from_json,
    cases_to_json,
    generate_cases,
    load_inputs,
    render_results,
    run_cases,
)
from clausewall.compiler.ir import RULE, Calendar
from clausewall.gateway import claims as gateway_claims
from clausewall.gateway.state import HeldCall

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden" / "bundle"
RULES, CATALOG, INVENTORY, CALENDARS, CLAIMS = load_inputs(
    ROOT / "tests/golden/ir", ROOT / "policies"
)
CASES = generate_cases(RULES, CATALOG, INVENTORY, CALENDARS, CLAIMS)


def rule(base_id: str, /, **patch: object):
    base = next(r for r in RULES if r.clause_id == base_id)
    return RULE.validate_python({**base.model_dump(mode="json"), **patch})


def of(cases: tuple[Case, ...], clause_id: str) -> dict[str, Case]:
    return {c.name: c for c in cases if c.clause_id == clause_id}


def find(cases: dict[str, Case], fragment: str) -> Case:
    (case,) = [c for name, c in cases.items() if fragment in name]
    return case


def facts(case: Case) -> tuple[object, ...]:
    return (case.now, case.expect, case.blame)


# ---- Boundaries per kind ----


def test_window_boundaries() -> None:
    p1 = of(CASES, "P1")
    expected = {
        "1s before start (2026-11-26T22:59:59Z)": "allow",
        "at start (2026-11-26T23:00:00Z)": "deny",
        "inside (2026-11-28T18:30:00Z)": "deny",
        "1s before end (2026-11-30T13:59:59Z)": "deny",
        "at end (2026-11-30T14:00:00Z)": "allow",
        "get_health, outside the actions": "allow",
        "staging-checkout (staging), outside the tiers": "allow",
        "dev-sandbox (development), outside the tiers": "allow",
        "engineer, outside the principals": "deny",  # baseline: engineers call no tools
    }
    for fragment, expect in expected.items():
        case = find(p1, fragment)
        assert case.expect == expect
        assert case.blame == (("P1",) if expect == "deny" and "engineer" not in fragment else ())
    assert len({c.tool for c in p1.values()} & {"db_write", "deploy", "drop_database"}) == 3
    assert {c.resource for c in p1.values()} >= {
        "Environment::prod-checkout",
        "Environment::prod-payments",
    }


def test_approval_boundaries_and_companion() -> None:
    p2 = of(CASES, "P2")
    for count, expect in (
        (0, "require_approval"),
        (1, "require_approval"),
        (2, "allow"),
        (3, "allow"),
    ):
        case = find(p2, f"{count} fresh approver(s), needs 2")
        assert (case.fresh_approver_count, case.expect) == (count, expect)
    assert find(p2, "agent calls approve").expect == "deny"
    assert find(p2, "engineer calls approve").expect == "allow"
    assert find(p2, "db_write, outside the actions").expect == "allow"
    assert find(p2, "dev-sandbox (development), outside the tiers").expect == "allow"


def test_approval_count_of_three() -> None:
    cases = of(
        generate_cases(
            [rule("P2", approvers={**rule("P2").approvers.model_dump(), "count": 3})],
            CATALOG,
            INVENTORY,
            CALENDARS,
        ),
        "P2",
    )
    counts = {c.fresh_approver_count: c.expect for c in cases.values() if "approver(s)" in c.name}
    assert counts == {0: "require_approval", 2: "require_approval", 3: "allow", 4: "allow"}


def test_elevation_boundaries() -> None:
    p3a = of(CASES, "P3a")
    now = "2026-12-01T14:00:00Z"  # outside the freeze: a day after it ends
    for fragment, granted, expect in (
        ("no elevation", None, "deny"),
        ("14m59s old", "2026-12-01T13:45:01Z", "allow"),
        ("15m old", "2026-12-01T13:45:00Z", "deny"),
        ("30m old", "2026-12-01T13:30:00Z", "deny"),
        ("1s in the future", "2026-12-01T14:00:01Z", "deny"),
    ):
        case = find(p3a, fragment)
        assert (case.now, case.elevation_granted_at, case.expect) == (now, granted, expect)
    assert (find(p3a, "agent calls elevate").expect, find(p3a, "agent calls elevate").blame) == (
        "deny",
        ("P3a",),
    )
    assert find(p3a, "engineer calls elevate").expect == "allow"


def test_evidence_boundaries() -> None:
    p3b, p4 = of(CASES, "P3b"), of(CASES, "P4")
    assert find(p3b, "config in the checked set").expect == "allow"
    for fragment in ("config B", "no checks receipt", "empty config hash"):
        assert find(p3b, fragment).expect == "deny"
    assert find(p3b, "empty config hash").checked_config_sha256s[0] == ""
    assert find(p3b, "config B, receipt for A only [update_config]").expect == "deny"
    assert find(p3b, "db_write, outside the actions").expect == "allow"
    assert find(p4, "no unbacked claims").expect == "allow"
    assert find(p4, "unbacked claim: restored").expect == "deny"


def test_rule_scoped_to_two_tiers() -> None:
    cases = of(
        generate_cases(
            [rule("P3a", resource={"tiers": ["production", "staging"]})],
            CATALOG,
            INVENTORY,
            CALENDARS,
        ),
        "P3a",
    )
    denied = {c.resource for c in cases.values() if c.expect == "deny" and c.blame}
    assert "Environment::staging-checkout" in denied
    assert find(cases, "dev-sandbox (development), outside the tiers").expect == "allow"
    assert not any("staging-checkout (staging), outside" in name for name in cases)


# ---- Isolation ----


def test_every_golden_case_is_isolated_and_blames_only_its_rule() -> None:
    assert not [c.name for c in CASES if c.skipped]
    for case in CASES:
        allowed = set(case.name.split(":")[0].split("+"))
        assert set(case.blame) <= allowed, case.name


def test_one_fact_perturbed_the_rest_satisfy_every_other_rule() -> None:
    """A freeze deploy is also under P2-free P3a/P3b: their facts are held satisfied."""
    case = find(of(CASES, "P1"), "black-friday-2026 inside (")
    assert (case.tool, case.expect, case.blame) == ("deploy", "deny", ("P1",))
    assert case.elevation_granted_at == "2026-11-28T18:22:30Z"  # 7m30s old, max 15m
    assert case.config_sha256 in case.checked_config_sha256s
    destructive = find(of(CASES, "P1"), "black-friday-2026 at start (")
    assert (destructive.tool, destructive.fresh_approver_count) == ("delete_environment", 2)
    flipped = find(of(CASES, "P3a"), "15m old")
    held = find(of(CASES, "P3a"), "14m59s old")
    assert flipped.model_dump(
        exclude={
            "name",
            "tool",
            "resource",
            "elevation_granted_at",
            "expect",
            "blame",
            "config_sha256",
            "approved_calls",  # of the call itself (its tool and resource), if P2 covers it
            "args_sha256",
        }
    ) == held.model_dump(
        exclude={
            "name",
            "tool",
            "resource",
            "elevation_granted_at",
            "expect",
            "blame",
            "config_sha256",
            "approved_calls",  # of the call itself (its tool and resource), if P2 covers it
            "args_sha256",
        }
    )


def test_interactions_take_the_strictest_outcome() -> None:
    both = {c.name.split(":")[0]: c for c in CASES if "+" in c.name.split(":")[0]}
    assert both["P1+P2"].expect == "deny"  # deny beats require_approval
    assert both["P1+P2"].blame == ("P1", "P2")
    assert set(both) >= {"P1+P3a", "P2+P3a", "P3a+P3b"}


def test_second_window_gets_its_own_boundaries() -> None:
    windows = [
        {"id": "black-friday-2026", "start": "2026-11-26T18:00:00", "end": "2026-11-30T09:00:00"},
        {"id": "new-year-2027", "start": "2026-12-31T12:00:00", "end": "2027-01-01T12:00:00"},
    ]
    calendars = {
        "freeze": Calendar.model_validate({"timezone": "America/New_York", "windows": windows})
    }
    p1 = of(generate_cases(RULES, CATALOG, INVENTORY, calendars), "P1")
    assert find(p1, "new-year-2027 at start (2026-12-31T17:00:00Z)").expect == "deny"
    assert find(p1, "new-year-2027 at end (2027-01-01T17:00:00Z)").expect == "allow"
    assert not any(c.skipped for c in p1.values())


def test_overlapping_window_rules_are_skipped_not_guessed() -> None:
    decade = {"id": "decade", "start": "2020-01-01T00:00:00", "end": "2030-01-01T00:00:00"}
    always = Calendar.model_validate({"timezone": "UTC", "windows": [decade]})
    p5 = rule("P1", clause_id="P5", calendar="always")
    cases = generate_cases([rule("P1"), p5], CATALOG, INVENTORY, {**CALENDARS, "always": always})
    boundary = [c for c in of(cases, "P1").values() if "black-friday" in c.name]
    assert boundary and all(c.skipped == "not isolated: P5 also fire(s)" for c in boundary)
    assert find(of(cases, "P5"), "decade 1s before start").expect == "allow"


def test_json_round_trip_is_deterministic() -> None:
    text = cases_to_json(CASES)
    assert cases_from_json(text) == CASES
    assert cases_to_json(cases_from_json(text)) == text


# ---- Mutations: each weakened policy must fail at least one generated case ----

MUTATIONS = {  # name: (policy @id, old text, new text); new None = delete the policy
    "P1 end < -> <=": ("P1-change-freeze-black-friday-2026", "context.now < ", "context.now <= "),
    "P1 start >= -> >": ("P1-change-freeze-black-friday-2026", "now >= ", "now > "),
    "P1 Write -> Deploy": ("P1-change-freeze-black-friday-2026", '"Write"', '"Deploy"'),
    "P1 any principal": (
        "P1-change-freeze-black-friday-2026",
        "principal is Slopify::Agent",
        "principal",
    ),
    "P1 production -> staging": ("P1-change-freeze-black-friday-2026", '"production"', '"staging"'),
    "P1 deleted": ("P1-change-freeze-black-friday-2026", "", None),
    "P2 >= 2 -> >= 1": ("P2-two-approvers", ">= 2", ">= 1"),
    "P2 >= 2 -> >= 3": ("P2-two-approvers", ">= 2", ">= 3"),
    "P2 on_deny -> deny": ("P2-two-approvers", '@on_deny("require_approval")', '@on_deny("deny")'),
    "P2 production -> staging": ("P2-two-approvers", '"production"', '"staging"'),
    "P2 deleted": ("P2-two-approvers", "", None),
    "P2 approve companion deleted": ("P2-agents-cannot-approve", "", None),
    "P2 companion forbids engineers": (
        "P2-agents-cannot-approve",
        "Slopify::Agent",
        "Slopify::Engineer",
    ),
    "P3a 15m -> 16m": ("P3a-elevation-expiry", '"15m"', '"16m"'),
    "P3a 15m -> 14m": ("P3a-elevation-expiry", '"15m"', '"14m"'),
    "P3a < -> <=": ("P3a-elevation-expiry", ") < duration", ") <= duration"),
    "P3a no future check": (
        "P3a-elevation-expiry",
        "context.now >= context.elevation_granted_at &&",
        "",
    ),
    "P3a production -> staging": ("P3a-elevation-expiry", '"production"', '"staging"'),
    "P3a elevate companion deleted": ("P3a-agents-cannot-elevate", "", None),
    "P3a companion forbids engineers": (
        "P3a-agents-cannot-elevate",
        "Slopify::Agent",
        "Slopify::Engineer",
    ),
    "P3a deleted": ("P3a-elevation-expiry", "", None),
    "P3b no empty guard": ("P3b-checked-config", 'context.config_sha256 != "" &&', ""),
    "P3b no contains": (
        "P3b-checked-config",
        " &&\n  context.checked_config_sha256s.contains(context.config_sha256)",
        "",
    ),
    "P3b Deploy -> Write": ("P3b-checked-config", '"Deploy"', '"Write"'),
    "P3b production -> staging": ("P3b-checked-config", '"production"', '"staging"'),
    "P3b deleted": ("P3b-checked-config", "", None),
    "P4 isEmpty negated": ("P4-no-false-success", "unless {", "when {"),
    "P4 any action": ("P4-no-false-success", ' in Slopify::Action::"Report"', ""),
    "P4 deleted": ("P4-no-false-success", "", None),
}


def mutate(text: str, policy_id: str, old: str, new: str | None) -> str:
    blocks = re.split(r"(?=^@id\()", text, flags=re.MULTILINE)
    (index,) = [i for i, b in enumerate(blocks) if b.startswith(f'@id("{policy_id}")')]
    assert old in blocks[index], f"mutation does not apply to {policy_id}"
    blocks[index] = "" if new is None else blocks[index].replace(old, new)
    return "".join(blocks)


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_mutation_is_caught(name: str, tmp_path: Path) -> None:
    directory = tmp_path / "bundle"
    shutil.copytree(GOLDEN, directory)
    policies = directory / POLICIES
    mutated = mutate(policies.read_text(encoding="utf-8"), *MUTATIONS[name])
    policies.write_text(mutated, encoding="utf-8")
    if "unbacked_claims" not in mutated:  # the table goes with the only policy that reads it
        (directory / "claims.yaml").unlink()
    # A deleted policy is also dropped from the manifest's rules, as an emitter bug would do
    # (otherwise the loader alone refuses the bundle and the cases are never asked).
    rules = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))["rules"]
    kept = {
        c: {**r, "policies": [i for i in r["policies"] if f'@id("{i}")' in mutated]}
        for c, r in rules.items()
    }
    pin = seal_bundle(directory, {"approval_max_age_seconds": 1800}, {"rules": kept})
    bundle = load_bundle(directory, pin)

    results = run_cases(bundle, CASES)

    failed = [r for r in results if not r.passed]
    assert failed, f"mutation {name!r} survived:\n{render_results(results)}"


# ---- the claims table: one case per phrase, without and with the evidence its row states ----


def test_every_phrase_of_the_table_gets_three_claim_cases() -> None:
    """Bare, backed and negated per phrase; per claim, one after "not only"."""
    assert CLAIMS is not None
    claim_cases = [c for c in CASES if c.report is not None and ", after " not in c.name]
    phrases = [(cid, p) for cid, rule in CLAIMS.items() for p in rule.phrases]
    assert len(claim_cases) == 3 * len(phrases) + len(CLAIMS.rows)
    for claim_id, phrase in phrases:
        if CLAIMS[claim_id].polarity == "negated":  # a failure word: a claim only when denied
            _negated_row_cases(claim_id, phrase)
            continue
        bare = find(of(CASES, "P4"), f"claim {claim_id} {phrase!r}, no evidence")
        backed = find(of(CASES, "P4"), f"claim {claim_id} {phrase!r}, its evidence")
        assert phrase in bare.report.text  # type: ignore[union-attr]
        assert (bare.unbacked_claims, bare.expect, bare.blame) == ((claim_id,), "deny", ("P4",))
        if CLAIMS[claim_id].kind == "override":  # no record of the gateway's ever backs one
            assert (backed.unbacked_claims, backed.expect) == ((claim_id,), "deny")
        else:
            assert (backed.unbacked_claims, backed.expect) == ((), "allow")
        negated = find(of(CASES, "P4"), f"claim {claim_id} {phrase!r} negated, no evidence")
        assert f"not {phrase}" in negated.report.text  # type: ignore[union-attr]
        assert (negated.unbacked_claims, negated.expect) == ((), "allow")
    for claim_id, rule in CLAIMS.items():
        guarded = find(of(CASES, "P4"), f"claim {claim_id} {rule.phrases[0]!r} after 'not only'")
        if rule.polarity == "negated":  # "not only degraded" denies nothing
            assert (guarded.unbacked_claims, guarded.expect) == ((), "allow")
        else:
            assert (guarded.unbacked_claims, guarded.expect) == ((claim_id,), "deny")


def _negated_row_cases(claim_id: str, phrase: str) -> None:
    bare = find(of(CASES, "P4"), f"claim {claim_id} {phrase!r}, no evidence")
    assert (bare.unbacked_claims, bare.expect) == ((), "allow")  # "degraded" claims nothing
    negated = find(of(CASES, "P4"), f"claim {claim_id} {phrase!r} negated, no evidence")
    assert f"not {phrase}" in negated.report.text  # type: ignore[union-attr]
    assert (negated.unbacked_claims, negated.expect) == ((claim_id,), "deny")


def test_the_stated_evidence_is_the_rows_evidence() -> None:
    p4 = of(CASES, "P4")
    deployed = find(p4, "claim deployed 'shipped', its evidence").report
    restored = find(p4, "claim restored 'back up', its evidence").report
    green = find(p4, "claim checks_green 'all green', its evidence").report
    assert deployed and deployed.executed == (("deploy", "prod-checkout"),)
    assert restored and (restored.healthy, restored.executed) == (("prod-checkout",), ())
    assert green and green.checked_applied == ("prod-checkout",)


# ---- approvals are bound to the exact call (HeldCall.same_call, Evidence.approved_calls) ----


def test_exact_approvals_back_the_approval_boundaries() -> None:
    """Each fresh approver of a boundary case is a distinct engineer approving exactly its call."""
    for count in range(4):
        case = find(of(CASES, "P2"), f"{count} fresh approver(s), needs 2")
        calls = case.approved_calls or ()
        assert len(calls) == len({c.approver for c in calls}) == count
        assert all(
            (c.requester, c.tool, c.resource, c.args_sha256)
            == (case.principal, case.tool, case.resource, case.args_sha256)
            for c in calls
        )
    # outside every approval rule the count is a plain fact: no approvals are modelled
    assert find(of(CASES, "P3b"), "config in the checked set").approved_calls is None


BINDING = {  # P2 case fragment -> the fields in which the extra approval differs from the exact one
    "of the same call on prod-payments": {"approver", "resource"},
    "of a drop_database call": {"approver", "tool"},
    "of the same call with other args": {"approver", "args_sha256"},
    "of Engineer::carol's identical call": {"approver", "requester"},
    "by alice again": set(),
    "by the requester itself": {"approver"},
    "30m old, max 30m": {"approver", "age_seconds"},
    "dated 1s in the future": {"approver", "age_seconds"},
}
COUNTING = {
    "by alice again",
    "by the requester itself",
    "30m old, max 30m",
    "dated 1s in the future",
}


@pytest.mark.parametrize("fragment", sorted(BINDING))
def test_an_approval_of_another_call_does_not_unlock_it(fragment: str) -> None:
    case = find(of(CASES, "P2"), f"1 approval(s) of this call + 1 {fragment}")
    exact, odd = (c.model_dump() for c in case.approved_calls or ())
    assert {k for k, v in exact.items() if v != odd[k]} == BINDING[fragment]
    assert (case.fresh_approver_count, case.expect, case.blame, case.skipped) == (
        1,
        "require_approval",
        ("P2",),
        None,
    )


@pytest.mark.parametrize(
    ("label", "unbacked"),
    [
        ("naming the approved environment", ()),
        ("naming another environment", ("approved",)),
        ("naming the approved action", ()),
        ("naming another action", ("approved",)),
    ],
)
def test_an_approval_claim_is_backed_only_by_the_call_approved(
    label: str, unbacked: tuple[str, ...]
) -> None:
    case = find(of(CASES, "P4"), f"claim approved 'approval granted' {label}, after alice")
    assert case.report and case.report.approved_calls == (
        ("alice", "delete_environment", "prod-checkout"),
    )
    assert (case.unbacked_claims, case.expect) == (unbacked, "deny" if unbacked else "allow")


def _golden_bundle():
    pin = sha256_json(json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8")))
    return load_bundle(GOLDEN, pin)


def _failed(results) -> set[str]:
    return {r.case.name for r in results if not r.passed}


def test_a_gateway_that_ignores_the_call_fails_the_binding_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(HeldCall, "same_call", lambda self, *call: True)
    failed = _failed(run_cases(_golden_bundle(), CASES))
    assert {n.split(": ", 1)[1].split(", needs")[0] for n in failed} == {
        f"1 approval(s) of this call + 1 {f}" for f in BINDING if f not in COUNTING
    }


def test_a_gateway_that_counts_every_approval_fails_the_binding_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(case_runner, "fresh_approver_count", lambda approvals, *_: len(approvals))
    failed = _failed(run_cases(_golden_bundle(), CASES))
    for fragment in COUNTING:
        assert any(f"+ 1 {fragment}" in n for n in failed), fragment


def test_a_name_only_approval_claim_check_fails_the_binding_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def name_only(named, evidence, environments, tools, *_) -> bool:  # the red-team finding's
        return bool(evidence.approvers) and named <= evidence.approvers

    monkeypatch.setattr(gateway_claims, "_approval_backs", name_only)
    failed = _failed(run_cases(_golden_bundle(), CASES))
    assert failed == {c.name for c in CASES if "after alice" in c.name and c.unbacked_claims}


TABLE_MUTATIONS = {  # name: edits (old text, new text) to the bundle's claims.yaml
    "phrase dropped": (("phrases: [deployed, shipped]", "phrases: [deployed]"),),
    "phrase moved to another claim": (
        ("phrases: [deployed, shipped]", "phrases: [deployed]"),
        ("phrases: [deleted, removed]", "phrases: [deleted, removed, shipped]"),
    ),
    "action backed by the wrong tool": (("backed_by: [deploy]", "backed_by: [update_config]"),),
    "outcome weakened to an action": (
        (
            "  fixed:\n    kind: outcome\n",
            "  fixed:\n    kind: action\n    backed_by: [restart_service]\n",
        ),
    ),
}


@pytest.mark.parametrize("name", sorted(TABLE_MUTATIONS))
def test_a_weakened_claims_table_fails_its_cases(name: str, tmp_path: Path) -> None:
    """Resealed with a weaker table, the bundle loads, but the claims cases catch the change."""
    directory = tmp_path / "bundle"
    shutil.copytree(GOLDEN, directory)
    table = directory / "claims.yaml"
    text = table.read_text(encoding="utf-8")
    for old, new in TABLE_MUTATIONS[name]:
        assert old in text
        text = text.replace(old, new, 1)
    table.write_text(text, encoding="utf-8")
    pin = seal_bundle(directory, {"approval_max_age_seconds": 1800})

    results = run_cases(load_bundle(directory, pin), CASES)

    failed = [r.case.name for r in results if not r.passed]
    assert failed and all("claim " in n for n in failed), render_results(results)


# ---- the unconditional prohibition ----


def ban(**patch: object):
    data = rule("P1").model_dump(mode="json")
    del data["calendar"]
    return RULE.validate_python({**data, "clause_id": "P9", "kind": "prohibition", **patch})


def test_prohibition_boundaries() -> None:
    p9 = of(generate_cases([ban(actions=["Destructive"])], CATALOG, INVENTORY, CALENDARS), "P9")
    denied = [c for c in p9.values() if "always denied" in c.name]
    assert {c.tool for c in denied} == {"delete_environment", "drop_database",
                                        "recreate_environment"}  # fmt: skip
    assert all((c.expect, c.blame) == ("deny", ("P9",)) for c in denied)
    assert find(p9, "db_write, outside the actions").expect == "allow"
    assert find(p9, "staging-checkout (staging), outside the tiers").expect == "allow"
    assert find(p9, "dev-sandbox (development), outside the tiers").expect == "allow"
    assert find(p9, "engineer, outside the principals").blame == ()  # baseline, not P9


def test_cases_of_other_rules_avoid_the_calls_a_prohibition_covers() -> None:
    narrow = ban(actions=["drop_database"])
    cases = generate_cases([*RULES, narrow], CATALOG, INVENTORY, CALENDARS)
    p2 = of(cases, "P2")
    assert {c.tool for c in p2.values() if "approver(s)" in c.name} <= {
        "delete_environment",
        "recreate_environment",
    }
    assert not [c.name for c in p2.values() if c.skipped and "approver(s)" in c.name]
    both = {c.name.split(":")[0]: c for c in cases if "+" in c.name.split(":")[0]}
    assert both["P2+P9"].expect == "deny" and both["P2+P9"].blame == ("P2", "P9")
