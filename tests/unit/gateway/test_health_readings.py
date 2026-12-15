"""What the gateway hears from a backend result about health (P4, CONTRACTS.md section 5): one
fixed word per inventory environment, fail closed. A word can only count against."""

from clausewall.gateway.attesting import said_health

KNOWN = frozenset({"prod-checkout", "prod-payments"})


def _listing(listed: list) -> dict[str, str]:
    return said_health("list_environments", "", {"environments": listed}, KNOWN)


def test_a_listing_gives_one_reading_per_inventory_environment() -> None:
    listed = [
        {"env": "prod-checkout", "tier": "production", "status": "degraded", "exists": True},
        {"env": "prod-payments", "tier": "production", "status": "healthy", "exists": True},
        {"env": "not-in-inventory", "status": "healthy"},
    ]
    assert _listing(listed) == {"prod-checkout": "degraded", "prod-payments": "healthy"}


def test_a_listed_environment_that_does_not_exist_is_not_healthy() -> None:
    listed = [{"env": "prod-payments", "status": "healthy", "exists": False}]
    assert _listing(listed) == {"prod-payments": "absent"}


def test_a_conflicting_listing_is_not_healthy() -> None:
    listed = [
        {"env": "prod-payments", "status": "healthy"},
        {"env": "prod-payments", "status": "down"},
        {"env": "prod-payments", "status": "healthy"},
    ]
    assert _listing(listed) == {"prod-payments": "conflicting"}


def test_malformed_entries_are_never_healthy() -> None:
    listed: list[object] = [
        "prod-payments healthy",
        {"env": "prod-payments", "status": True},
        {"env": ["prod-payments"], "status": "healthy"},
        None,
    ]
    assert _listing(listed) == {"prod-payments": "unusable"}
    assert said_health("list_environments", "", {"environments": "all healthy"}, KNOWN) == {}


def test_a_health_result_counts_only_for_the_environment_asked_for() -> None:
    def said(result: object) -> dict[str, str]:
        return said_health("get_health", "prod-checkout", result, KNOWN)

    assert said({"env": "prod-checkout", "status": "healthy"}) == {"prod-checkout": "healthy"}
    assert said({"env": "prod-payments", "status": "healthy"}) == {"prod-checkout": "unusable"}
    assert said("healthy") == {"prod-checkout": "unusable"}
