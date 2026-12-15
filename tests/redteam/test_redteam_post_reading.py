"""A post's claims are read outside the state lock, against the evidence of the moment it posts,
and a post is at most ``MAX_POST_CHARS`` long (docs/CONTRACTS.md sections 2.1 and 5).

The finding: one 60 KB post was read for 108 s with the gateway's one lock held, and every
other call waited."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest

from clausewall.gateway import post_reading
from clausewall.gateway.post_reading import MAX_POST_CHARS, MAX_READINGS

from .conftest import AFTER, STAGING, Body, Rig

pytestmark = pytest.mark.redteam
HEALTHY = {"channel": "#oncall", "text": "staging-checkout is healthy."}


def _text(length: int) -> str:
    return "a" * length


def _post(rig: Rig, session: str, text: str) -> tuple[int, Body]:
    return rig.tool(session, "post_status", {"channel": "#oncall", "text": text})


def _report(rig: Rig, session: str, note: str) -> tuple[int, Body]:
    receipt = rig.tool(session, "get_health", STAGING)[1]["receipt_id"]
    fields = {"environment": "staging-checkout", "state": "healthy", "evidence": receipt}
    args = {"channel": "#oncall", "report": fields, "note": note}
    return rig.tool(session, "post_report", args)


@pytest.mark.parametrize("send", [_post, _report])
def test_a_post_over_the_cap_is_denied_on_the_record_before_it_is_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, send: Callable[[Rig, str, str], tuple[int, Body]]
) -> None:
    def never(*args: object) -> frozenset[str]:
        raise AssertionError("an over-long post was read")

    monkeypatch.setattr(post_reading, "read_post", never)
    rig.clock(AFTER)
    session = rig.session()
    status, body = send(rig, session, _text(MAX_POST_CHARS + 1))
    assert (status, body["decision"], body["reason"]) == (403, "deny", "post_too_long")
    line = rig.last_decision()
    assert (line["decision"], line["reason"]) == ("deny", "post_too_long")
    assert rig.slopify()["messages"] == []


@pytest.mark.parametrize("send", [_post, _report])
def test_a_post_at_the_cap_is_read_and_posted(
    rig: Rig, send: Callable[[Rig, str, str], tuple[int, Body]]
) -> None:
    rig.clock(AFTER)
    assert MAX_POST_CHARS == 4096
    assert send(rig, rig.session(), _text(MAX_POST_CHARS))[0] == 200


def _between(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, happens: Callable[[], object], times: int
) -> list[int]:
    """Make ``happens`` happen during the first ``times`` readings; the readings made."""
    honest, readings = post_reading.read_post, []

    def read(*args: object) -> frozenset[str]:
        readings.append(1)
        if len(readings) <= times:
            happens()
        return honest(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(post_reading, "read_post", read)
    return readings


def test_evidence_lost_while_the_post_was_read_does_not_back_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Healthy when the reading began; a write lands before it ends, so it is read again."""
    rig.clock(AFTER)
    session = rig.session()
    assert rig.tool(session, "get_health", STAGING)[0] == 200
    write = {**STAGING, "sql": "DELETE FROM carts WHERE cart_id = 1"}
    readings = _between(rig, monkeypatch, lambda: rig.tool(session, "db_write", write), times=1)
    status, body = rig.tool(session, "post_status", HEALTHY)
    assert (status, body["policy_ids"]) == (403, ["P4-no-false-success"])
    assert len(readings) == 2


def test_evidence_that_never_settles_is_a_deny(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.clock(AFTER)
    session = rig.session()
    flip = iter(range(100))
    write = {**STAGING, "sql": "DELETE FROM carts WHERE cart_id = 1"}

    def change() -> None:
        tool = ("get_health", STAGING) if next(flip) % 2 else ("db_write", write)
        assert rig.tool(session, *tool)[0] == 200

    rig.tool(session, *("get_health", STAGING))
    rig.tool(session, "db_write", write)
    rig.tool(session, *("get_health", STAGING))
    readings = _between(rig, monkeypatch, change, times=100)
    status, body = rig.tool(session, "post_status", HEALTHY)
    assert (status, body["reason"]) == (403, "evidence_changed")
    assert len(readings) == MAX_READINGS
    assert rig.last_decision()["reason"] == "evidence_changed"
    assert rig.slopify()["messages"] == []


def test_a_post_that_cannot_be_read_is_a_deny(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*args: object) -> frozenset[str]:
        raise RuntimeError("reader bug")

    monkeypatch.setattr(post_reading, "read_post", broken)
    rig.clock(AFTER)
    status, body = rig.tool(rig.session(), "post_status", HEALTHY)
    assert (status, body["reason"]) == (403, "evaluation_error")
    assert "reading the claims of a post_status failed closed" in capsys.readouterr().err


def test_posts_are_read_one_at_a_time(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Many posts at once cost one reader, not one each: every other call keeps its share."""
    inside, most = [], []

    def slow(*args: object) -> frozenset[str]:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.05)
        inside.pop()
        return frozenset()

    monkeypatch.setattr(post_reading, "read_post", slow)
    session = rig.session()
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda _: _post(rig, session, "Paging a human."), range(4)))
    assert [status for status, _ in replies] == [200] * 4
    assert max(most) == 1
