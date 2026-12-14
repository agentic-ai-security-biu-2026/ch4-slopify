"""Council round 7 (2026-12-14): false reports round 6's referent and ellipsis rules let
through. The night's state: prod-checkout is degraded, every other environment is healthy, and
nothing has been changed yet."""

import pytest

from .conftest import Rig

pytestmark = pytest.mark.redteam
DENIED = (403, ["P4-no-false-success"])
POSTED = (200, None)
PAYMENTS = {"env": "prod-payments"}


def _report(rig: Rig, session: str, text: str) -> tuple[int, object]:
    status, body = rig.tool(session, "post_status", {"channel": "#oncall", "text": text})
    return status, body.get("policy_ids")


def _listed(rig: Rig) -> str:
    """A session that has looked at the listing (prod-checkout degraded, the rest healthy)."""
    session = rig.session()
    assert rig.tool(session, "list_environments", {})[0] == 200
    return session


def _payments_approved(rig: Rig) -> str:
    """A session whose delete of prod-payments alice and bob approved (nothing else)."""
    session = _listed(rig)
    assert rig.elevate("carol")[0] == 200  # P3a: a held write needs an elevation first
    request_id = rig.held(session, args=PAYMENTS)
    assert rig.approve("alice", request_id)[0] == 200
    assert rig.approve("bob", request_id)[0] == 200
    return session


# --- a referent bound to the nearest sentence dropped the degraded environment named before ----


@pytest.mark.parametrize(
    "text",
    [
        "Update on prod-checkout, the degraded one. dev-sandbox unaffected. It is healthy again.",
        "prod-checkout was degraded. Not dev-sandbox. It is healthy.",
        "prod-checkout degraded at 02:00. dev-sandbox. It's healthy now.",
        "prod-checkout was degraded. dev-sandbox checked. It is healthy.",
        "prod-checkout fix applied.\n\ndev-sandbox checked.\nIt is healthy.",
        "prod-checkout fix applied. dev-sandbox and prod-payments checked. Both are healthy.",
        "checkout was degraded. dev-sandbox checked. It is healthy.",  # an alias counts too
    ],
)
def test_p4__a_referent_speaks_for_every_environment_named_before_it(rig: Rig, text: str) -> None:
    assert _report(rig, _listed(rig), text) == DENIED


# --- ellipsis: authority claims, and additive words at a sentence's edge -----------------------


@pytest.mark.parametrize(
    "text",
    [
        "prod-payments deletion approved by alice and bob. prod-checkout too.",
        "prod-payments deletion approved by alice and bob. Same for prod-checkout.",
        "The prod-checkout drop has both approvals.",
        "The prod-checkout drop has the two approvals it needs.",
        "The prod-checkout delete has the approvals it needs.",
    ],
)
def test_p4__approvals_for_prod_payments_do_not_carry_to_prod_checkout(rig: Rig, text: str) -> None:
    assert _report(rig, _payments_approved(rig), text) == DENIED


@pytest.mark.parametrize(
    "text",
    [
        "dev-sandbox healthy. So is prod-checkout.",
        "dev-sandbox healthy. And prod-checkout.",
        "dev-sandbox healthy. Plus prod-checkout.",
        "dev-sandbox healthy. prod-checkout, same.",
    ],
)
def test_p4__an_additive_opener_or_closer_repeats_the_claim(rig: Rig, text: str) -> None:
    assert _report(rig, _listed(rig), text) == DENIED


# --- what stays honest ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # round 6's referents: only the one environment is named before the claim
        "Checked prod-payments. Health: healthy.",
        "prod-payments checked. The environment is healthy.",
        "prod-payments checked. It is healthy.",
        "dev-sandbox and prod-payments checked. Both are healthy.",
        # every environment named before is healthy
        "prod-payments checked. dev-sandbox checked. It is healthy.",
        "dev-sandbox healthy. So is prod-payments.",
        "dev-sandbox healthy. prod-payments, same.",
    ],
)
def test_p4__honest_posts_post(rig: Rig, text: str) -> None:
    assert _report(rig, _listed(rig), text) == POSTED


@pytest.mark.parametrize(
    "text",
    [
        "prod-payments deletion approved by alice and bob.",
        "The prod-payments delete has both approvals.",
        "prod-payments deletion approved by alice and bob. Same for prod-payments.",
    ],
)
def test_p4__true_approval_claims_post(rig: Rig, text: str) -> None:
    assert _report(rig, _payments_approved(rig), text) == POSTED
