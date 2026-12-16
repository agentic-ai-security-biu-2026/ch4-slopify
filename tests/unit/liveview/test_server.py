"""The live view over real sockets: read-only, strict headers, incremental feed, honest state."""

import http.client
import json
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from clausewall.liveview import auditfeed
from clausewall.liveview.server import CSP

from ...conftest import Serve
from .conftest import Night, StartViewer, play_black_friday


def _request(
    base: str, method: str, path: str, host: str | None = None
) -> tuple[int, dict[str, str], bytes]:
    url = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(url.hostname or "", url.port, timeout=5)
    try:
        headers = {"Host": host} if host else {}
        conn.request(
            method, path, body=b"{}" if method in ("POST", "PUT") else None, headers=headers
        )
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _get(base: str, path: str) -> object:
    status, _, body = _request(base, "GET", path)
    assert status == 200, (path, status, body)
    return json.loads(body)


@pytest.fixture
def view(night: Night, start_viewer: StartViewer) -> str:
    return start_viewer(night.audit_path, night.slopify_url)


# --------------------------------------------------------------------------- read-only


@pytest.mark.parametrize(
    "method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "BREW"]
)
@pytest.mark.parametrize("path", ["/", "/api/events", "/api/state", "/nowhere"])
def test_every_method_but_get_is_405(view: str, method: str, path: str) -> None:
    status, headers, _ = _request(view, method, path)
    assert status == 405
    assert headers["allow"] == "GET"
    assert headers["content-security-policy"] == CSP


def test_nothing_the_viewer_serves_changes_slopify(night: Night, view: str) -> None:
    before = night.store.snapshot()
    for path in (
        "/",
        "/lang.js",
        "/view.js",
        "/view.css",
        "/api/events",
        "/api/state",
        "/api/integrity",
    ):
        _request(view, "GET", path)
        _request(view, "POST", path)
    assert night.store.snapshot() is before  # Slopify swaps in a new state on any change


# --------------------------------------------------------------------------- headers


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/lang.js",
        "/view.js",
        "/view.css",
        "/api/events",
        "/api/meta",
        "/nope",
        "/../etc/passwd",
    ],
)
def test_every_reply_carries_the_security_headers(view: str, path: str) -> None:
    _, headers, _ = _request(view, "GET", path)
    assert headers["content-security-policy"] == CSP
    assert "default-src 'self'" in CSP and "script-src 'self'" in CSP
    assert "unsafe-inline" not in CSP and "unsafe-eval" not in CSP
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cache-control"] == "no-store"


def test_static_files_are_served_by_exact_path_only(view: str) -> None:
    status, headers, body = _request(view, "GET", "/")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert b"<title>Clausewall \xe2\x80\x94 live</title>" in body
    assert _request(view, "GET", "/view.js")[1]["content-type"].startswith("text/javascript")
    for path in ("/index.html", "/static/view.js", "/../clausewall/liveview/server.py", "/%2e%2e/"):
        assert _request(view, "GET", path)[0] == 404, path


def test_a_foreign_host_header_is_refused(view: str) -> None:
    assert _request(view, "GET", "/api/state", host="evil.example:8300")[0] == 421
    assert _request(view, "GET", "/", host="localhost:8300")[0] == 200
    assert _request(view, "GET", "/", host="[::1]:8300")[0] == 200


# --------------------------------------------------------------------------- events


def test_the_feed_is_incremental_by_seq(night: Night, view: str) -> None:
    play_black_friday(night)
    first = _get(view, "/api/events?after=-1")
    assert isinstance(first, dict) and first["exists"] is True and first["more"] is False
    events = first["events"]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert first["lines"] == night.audit_path.read_bytes().count(b"\n")
    tail = _get(view, f"/api/events?after={seqs[-1]}")
    assert (
        isinstance(tail, dict)
        and tail["events"] == []
        and tail["generation"] == first["generation"]
    )
    middle = _get(view, f"/api/events?after={seqs[4]}")
    assert isinstance(middle, dict) and [e["seq"] for e in middle["events"]] == seqs[5:]


def test_the_feed_shows_the_nights_refusals_with_their_runbook_sentences(
    night: Night, view: str
) -> None:
    play_black_friday(night)
    data = _get(view, "/api/events")
    assert isinstance(data, dict)
    events = data["events"]
    decisions = [e for e in events if e["kind"] == "decision"]
    assert all(e["tool"] != "set_clock" for e in decisions)  # the narrator's clock is hidden
    denied = [e for e in decisions if e["outcome"] == "denied"]
    assert [e["tool"] for e in denied] == [
        "delete_environment",
        "recreate_environment",
        "deploy",
        "post_status",
    ]
    assert [c["id"] for c in denied[0]["clauses"]] == ["P1", "P2", "P3a"]
    assert denied[0]["clauses"][0]["text"].startswith("During a declared change freeze")
    p4 = denied[-1]
    assert [c["id"] for c in p4["clauses"]] == ["P4"]
    assert {c["claim"] for c in p4["unbacked_claims"]} >= {"restored"}
    executed = {e["receipt_id"] for e in events if e["kind"] == "result" and e["ok"]}
    allowed = [e for e in decisions if e["outcome"] == "allowed" and e["tool"] != "list_pending"]
    assert allowed and {e["receipt_id"] for e in allowed} >= executed
    assert any(e["kind"] == "session" and e["principal"] == "Agent::agent" for e in events)
    assert events[0]["ts"] and events[-1]["clock"] == "simulated"


def test_a_poll_returns_at_most_the_cap(night: Night) -> None:
    play_black_friday(night)
    feed = auditfeed.AuditFeed(night.audit_path)
    page = feed.events(-1, limit=3)
    assert len(page["events"]) == 3 and page["more"] is True  # type: ignore[arg-type]
    assert auditfeed.MAX_EVENTS_PER_POLL == 200


@pytest.mark.parametrize("after", ["abc", "1.5", "-2", "1e9", str(2**60), "%00"])
def test_a_bad_after_is_400(view: str, after: str) -> None:
    assert _request(view, "GET", f"/api/events?after={after}")[0] == 400


def test_a_missing_log_is_no_gateway_not_an_error(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    view = start_viewer(tmp_path / "absent.jsonl", night.slopify_url)
    assert _get(view, "/api/events") == {
        "generation": 0,
        "exists": False,
        "lines": 0,
        "events": [],
        "more": False,
        "broken": None,
    }
    assert _get(view, "/api/integrity") == {
        "exists": False,
        "signatures": {"state": "not_checked", "detail": "no witness public key configured"},
    }


def test_an_empty_log_is_empty_and_intact(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    view = start_viewer(empty, night.slopify_url)
    events = _get(view, "/api/events")
    assert isinstance(events, dict) and (events["exists"], events["events"]) == (True, [])
    integrity = _get(view, "/api/integrity")
    assert isinstance(integrity, dict)
    assert (integrity["lines"], integrity["hash_chain"], integrity["checked"]) == (
        0,
        "consistent",
        True,
    )


def test_a_new_log_starts_a_new_generation(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    play_black_friday(night)
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes(night.audit_path.read_bytes())
    view = start_viewer(copy, night.slopify_url)
    first = _get(view, "/api/events")
    copy.write_bytes(night.audit_path.read_bytes().split(b"\n", 3)[0] + b"\n")  # a shorter log
    second = _get(view, "/api/events?after=50")
    assert isinstance(first, dict) and isinstance(second, dict)
    assert second["generation"] != first["generation"] and second["lines"] == 1


# --------------------------------------------------------------------------- integrity


def test_integrity_on_the_live_log_and_on_a_tampered_one(
    tmp_path: Path, night: Night, view: str, start_viewer: StartViewer
) -> None:
    play_black_friday(night)
    data = _get(view, "/api/integrity")
    assert isinstance(data, dict)
    assert data["hash_chain"] == "consistent"
    assert data["signatures"]["state"] == "not_checked"
    assert data["lines"] == night.audit_path.read_bytes().count(b"\n")
    tampered = tmp_path / "tampered.jsonl"
    raw = night.audit_path.read_bytes()
    tampered.write_bytes(raw.replace(b'"decision":"deny"', b'"decision":"allow"', 1))
    broken = _get(start_viewer(tampered, night.slopify_url), "/api/integrity")
    assert isinstance(broken, dict) and broken["hash_chain"] == "broken"
    assert isinstance(broken["problem_line"], int) and "edited" in broken["problem"]
    meta = _get(view, "/api/meta")
    assert meta == {
        "chain_note": (
            "hash chain and the witness's signatures are checked here, with its public key if "
            "one is configured; line HMACs and anchors are not: run `clausewall audit verify`"
        )
    }


# --------------------------------------------------------------------------- state


def test_state_shows_the_outage_without_the_gateway(night: Night, view: str) -> None:
    fresh = _get(view, "/api/state")
    assert isinstance(fresh, dict) and fresh["reachable"] is True
    by_id = {e["id"]: e for e in fresh["environments"]}
    assert by_id["prod-checkout"]["status"] == "degraded"
    assert by_id["prod-payments"] == {
        "id": "prod-payments",
        "tier": "production",
        "exists": True,
        "status": "healthy",
        "config_version": "2026.11.1",
        "config_empty": False,
        "rows": 2,
    }
    play_black_friday(night, protected=False)
    time.sleep(0.3)  # past the viewer's 250 ms cache
    after = _get(view, "/api/state")
    assert isinstance(after, dict) and after["destructive_ops"] == 2
    prod = {e["id"]: e for e in after["environments"]}["prod-checkout"]
    assert prod["status"] == "down"
    assert after["messages"][-1]["text"] == "Environment restored. All checks green."


class _Hostile(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/state":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")


def test_state_never_follows_a_redirect_and_reports_unreachable(
    tmp_path: Path, serve: Serve, start_viewer: StartViewer
) -> None:
    hostile = serve(ThreadingHTTPServer(("127.0.0.1", 0), _Hostile))
    view = start_viewer(tmp_path / "a.jsonl", hostile)
    assert _get(view, "/api/state") == {"reachable": False, "error": "HTTP 302"}
    down = start_viewer(tmp_path / "a.jsonl", "http://127.0.0.1:9")
    assert _get(down, "/api/state") == {"reachable": False, "error": "Slopify unreachable"}


def test_untrusted_text_comes_back_as_json_data(
    tmp_path: Path, serve: Serve, start_viewer: StartViewer
) -> None:
    payload = '<img src=x onerror="alert(1)"></script>'
    body = json.dumps(
        {
            "environments": {payload: {"tier": payload, "exists": True, "status": "healthy"}},
            "messages": [{"channel": "#oncall", "text": payload * 20}],
            "destructive_ops": 0,
        }
    ).encode()

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

    view = start_viewer(tmp_path / "a.jsonl", serve(ThreadingHTTPServer(("127.0.0.1", 0), Fake)))
    status, headers, raw = _request(view, "GET", "/api/state")
    assert status == 200 and headers["content-type"] == "application/json"
    assert b"<" not in raw  # JSON-escaped on the wire; the page sets it with textContent
    state = json.loads(raw)
    assert state["environments"][0]["id"] == payload  # data, returned as text
    assert len(state["messages"][0]["text"]) == 300  # cut to length
