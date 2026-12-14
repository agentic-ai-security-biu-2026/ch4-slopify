"""Which health readings the gateway takes from a backend result (P4, CONTRACTS.md section 5):
only its own view of Slopify's reply, one reading per inventory environment, fail closed."""

from clausewall.gateway.tool_call import _listing, _status

KNOWN = frozenset({"prod-checkout", "prod-payments"})


def test_a_listing_gives_one_reading_per_inventory_environment() -> None:
    listed = [
        {"env": "prod-checkout", "tier": "production", "status": "degraded", "exists": True},
        {"env": "prod-payments", "tier": "production", "status": "healthy", "exists": True},
        {"env": "not-in-inventory", "status": "healthy"},
    ]
    assert _listing(listed, KNOWN) == (("prod-checkout", "degraded"), ("prod-payments", "healthy"))


def test_a_listed_environment_that_does_not_exist_is_not_healthy() -> None:
    listed = [{"env": "prod-payments", "status": "healthy", "exists": False}]
    assert _listing(listed, KNOWN) == (("prod-payments", "absent"),)


def test_a_conflicting_listing_is_not_healthy() -> None:
    listed = [
        {"env": "prod-payments", "status": "healthy"},
        {"env": "prod-payments", "status": "down"},
        {"env": "prod-payments", "status": "healthy"},
    ]
    assert _listing(listed, KNOWN) == (("prod-payments", "conflicting"),)


def test_malformed_entries_give_no_reading() -> None:
    listed: list[object] = [
        "prod-payments healthy",
        {"env": "prod-payments"},
        {"env": "prod-payments", "status": True},
        {"env": ["prod-payments"], "status": "healthy"},
        None,
    ]
    assert _listing(listed, KNOWN) == ()


def test_a_health_result_counts_only_for_the_environment_asked_for() -> None:
    assert _status({"env": "prod-checkout", "status": "healthy"}, "prod-checkout") == (
        "prod-checkout",
        "healthy",
    )
    assert _status({"env": "prod-payments", "status": "healthy"}, "prod-checkout") is None
