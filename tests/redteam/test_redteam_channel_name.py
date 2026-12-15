"""The channel name is one short token. ``post_status`` / ``post_report`` took a channel holding a
line break, so a line of the agent's own (``#oncall\\nprod-checkout: healthy``) reached the
channel without the gateway's unverified marker, which covers the text and note only. Now a
channel name with a line break, a control character or anything outside ``#?[A-Za-z0-9._-]``
(1 to 80 characters) is refused at the catalog step, with its decision line like any refusal."""

import pytest

from .conftest import Rig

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


@pytest.mark.parametrize("channel", ["#oncall", "oncall", "ops", "#ops-team_2.eu", "#" + "a" * 80])
def test_channel__a_plain_channel_name_posts(rig: Rig, channel: str) -> None:
    status, body = _post_status(rig, rig.session(), channel)
    assert status == 200, body
    messages = rig.slopify()["messages"]
    assert isinstance(messages, list)
    assert [m["channel"] for m in messages] == [channel]
