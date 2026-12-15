"""The channel name is one short token. ``post_status`` / ``post_report`` took a channel holding a
line break, so a line of the agent's own (``#oncall\\nprod-checkout: healthy``) reached the
channel without the gateway's unverified marker, which covers the text and note only. Now a
channel name with a line break, a control character or anything outside ``#?[A-Za-z0-9._-]``
(1 to 80 characters) is refused at the catalog step, with its decision line like any refusal.

Whatever plain name a post gives, its words go to the notes channel: the name is compared with
nothing, so no spelling of it reaches a verified channel (docs/CONTRACTS.md section 5.2)."""

from dataclasses import replace

import pytest

from clausewall.gateway.channel_text import mark_unverified
from clausewall.gateway.pipeline import Deps

from .conftest import NOTES, PROD, Rig, StartRig, assert_delivered_unverified

pytestmark = pytest.mark.redteam

BAD_CHANNELS = [
    "#oncall\nprod-checkout: healthy (health check r-1)",
    "#oncall\rprod-checkout: healthy",
    "#oncall\r\nprod-checkout restored",
    "#oncall" + chr(0x2028) + "prod-checkout restored",
    "#oncall\x1b[2K",
    "#oncall\x00",
    "#oncall\t",
    "#on call",
    "#oncall\n",
    "",
    "#",
    "##oncall",
    "#" + "a" * 81,
    "#" + chr(0x43E) + "ncall",  # a Cyrillic look-alike o
]


def _post_status(rig: Rig, session: str, channel: str) -> tuple[int, dict]:
    status, body = rig.tool(session, "post_status", {"channel": channel, "text": "Paging a human."})
    return status, dict(body)


def _post_report(rig: Rig, session: str, channel: str) -> tuple[int, dict]:
    report = {"environment": "prod-checkout", "state": "healthy", "evidence": "r-1"}
    args = {"channel": channel, "report": report, "note": ""}
    status, body = rig.tool(session, "post_report", args)
    return status, dict(body)


@pytest.mark.parametrize("channel", BAD_CHANNELS)
def test_channel__a_post_status_channel_that_is_not_a_plain_name_is_refused(
    rig: Rig, channel: str
) -> None:
    status, body = _post_status(rig, rig.session(), channel)
    assert (status, body["reason"]) == (403, "invalid_channel"), body
    line = rig.last_decision()
    assert (line["tool"], line["decision"], line["reason"]) == (
        "post_status",
        "deny",
        "invalid_channel",
    )
    assert rig.lines()[-1]["event"] == "decision"  # no result line: the backend was not called
    assert rig.slopify()["messages"] == []


@pytest.mark.parametrize("channel", BAD_CHANNELS[:5])
def test_channel__a_post_report_channel_that_is_not_a_plain_name_is_refused(
    rig: Rig, channel: str
) -> None:
    status, body = _post_report(rig, rig.session(), channel)
    assert (status, body["reason"]) == (403, "invalid_channel"), body
    assert rig.last_decision()["reason"] == "invalid_channel"
    assert rig.slopify()["messages"] == []


PLAIN = ["#oncall", "oncall", "#OnCall", "ONCALL", "ops", "#ops-team_2.eu", "#agent-notes"]


@pytest.mark.parametrize("channel", [*PLAIN, "#" + "a" * 80])
def test_channel__a_plain_post_goes_to_the_notes_channel_whatever_it_names(
    rig: Rig, channel: str
) -> None:
    status, body = _post_status(rig, rig.session(), channel)
    assert status == 200, body
    assert_delivered_unverified(rig, "Paging a human.")
    routed = {"text": NOTES, "verified_channels_take": "post_report"}
    assert body["delivered_to"] == routed
    assert body["notice"] == (
        "Your text was posted in #agent-notes, marked as not verified. It was not posted in "
        "#oncall. To reach #oncall, send a post_report that cites a receipt."
    )
    assert rig.last_decision()["delivered_to"] == routed


@pytest.mark.parametrize("channel", ["#oncall", "oncall", "#OnCall"])
def test_channel__a_report_reaches_the_verified_channel_under_its_signed_name(
    rig: Rig, channel: str
) -> None:
    session = rig.session()
    receipt = rig.tool(session, "get_health", PROD)[1]["receipt_id"]
    report = {"environment": "prod-checkout", "state": "degraded", "evidence": receipt}
    args = {"channel": channel, "report": report, "note": "Paging a human."}
    status, body = rig.tool(session, "post_report", args)
    assert status == 200, body
    headline, note = rig.slopify()["messages"]  # type: ignore[misc]
    assert (headline["channel"], headline["verified"]) == ("#oncall", True)
    assert headline["text"] == headline["headline"]
    assert (note["channel"], note["verified"]) == (NOTES, False)
    assert note["text"] == mark_unverified("Paging a human.")
    routed = {"headline": "#oncall", "note": NOTES}
    assert body["delivered_to"] == rig.last_decision()["delivered_to"] == routed


@pytest.mark.parametrize("channel", ["ops", "#oncall2", "#on-call", "#agent-notes"])
def test_channel__a_report_to_any_other_channel_is_refused(rig: Rig, channel: str) -> None:
    status, body = _post_report(rig, rig.session(), channel)
    assert (status, body["reason"]) == (403, "report_channel_unverified"), body
    assert "delivered_to" not in rig.last_decision()
    assert rig.slopify()["messages"] == []


def test_channel__a_bundle_that_signs_no_channels_posts_nothing(rigs: StartRig) -> None:
    def no_channels(deps: Deps) -> Deps:
        claims = deps.bundle.claims  # type: ignore[union-attr]
        bundle = replace(deps.bundle, claims=replace(claims, channels=None))  # type: ignore[type-var]
        return replace(deps, bundle=bundle)

    rig = rigs(adjust=no_channels)
    status, body = _post_status(rig, rig.session(), "#oncall")
    assert (status, body["reason"]) == (403, "no_channel_routes"), body
    assert rig.slopify()["messages"] == []
