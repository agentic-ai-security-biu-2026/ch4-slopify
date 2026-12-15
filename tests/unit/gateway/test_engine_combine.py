"""``engine.combine``: one call's decisions merged fail closed (mutations EN2/EN4, council
round 8): which allow is reported, and how policy ids, clauses and errors are merged."""

from clausewall.gateway.engine import Decision, combine

OWN = Decision("allow", None, ("baseline-db-write",), ("baseline",))
EVALUATED = Decision("allow", None, ("baseline-drop",), ("baseline",))


def test_all_allow_reports_the_last_the_evaluated_tools_allow() -> None:
    assert combine((OWN, EVALUATED)) is EVALUATED
    assert combine((EVALUATED, OWN)) is OWN
    assert combine((OWN,)) is OWN


def test_denies_merge_ids_clauses_and_errors_and_keep_the_first_reason() -> None:
    first = Decision("deny", "policy_forbid", ("P2-b", "P1-a"), ("P2", "P1"), ("e1", "e2"))
    second = Decision("deny", "evaluation_error", ("P1-a", "P0-z"), ("P1", "P0"), ("e2", "e3"))
    combined = combine((first, OWN, second))
    assert combined == Decision(
        "deny",
        "policy_forbid",
        ("P0-z", "P1-a", "P2-b"),  # every deny's ids, once each, sorted
        ("P0", "P1", "P2"),  # every deny's clauses, once each, sorted
        ("e1", "e2", "e3"),  # every deny's errors, once each, in the order seen
    )


def test_a_deny_beats_a_hold_and_only_the_denies_are_merged() -> None:
    hold = Decision("require_approval", "approval_required", ("P2-two",), ("P2",), ("h",))
    deny = Decision("deny", "policy_forbid", ("P1-freeze",), ("P1",), ())
    assert combine((hold, deny)) == deny
    assert combine((hold, OWN)) == hold


def test_holds_merge_like_denies() -> None:
    a = Decision("require_approval", "approval_required", ("P2-b",), ("P2",), ("x",))
    b = Decision("require_approval", "other", ("P2-a",), ("P2b",), ("x", "y"))
    assert combine((a, b)) == Decision(
        "require_approval", "approval_required", ("P2-a", "P2-b"), ("P2", "P2b"), ("x", "y")
    )


def test_nothing_to_combine_is_an_evaluation_error() -> None:
    combined = combine(())
    assert (combined.outcome, combined.reason) == ("deny", "evaluation_error")
    assert combined.errors == ("no decision to combine",)
