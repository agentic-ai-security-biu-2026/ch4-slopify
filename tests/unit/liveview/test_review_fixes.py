"""What the live view must not claim or show: forged lines, unsigned sentences, odd Host headers.

Each test is the repro of one review finding: a forger who can write the audit file but has no
key, an edited runbook, a lenient Host parser, a line nested past json's limit, a HEAD request
and a forged ``seq`` that would push the page's cursor past every real event.
"""

import http.client
import json
import shutil
import socket
import urllib.parse
from pathlib import Path

import pytest

from clausewall.auditcheck.chain import verify_chain
from clausewall.canonical import canonical_json, sha256_json
from clausewall.liveview import sentences as signed
from clausewall.liveview.auditfeed import AuditFeed
from clausewall.liveview.chain import check_chain
from clausewall.liveview.sentences import load_signed_sentences
from clausewall.liveview.server import host_name

from .conftest import KEY, RUNBOOK, Night, StartViewer, play_black_friday, signed_bundle


def _get(base: str, path: str, host: str | None = None) -> tuple[int, object]:
    url = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(url.hostname or "", url.port, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": host} if host else {})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read() or b"null")
    finally:
        conn.close()


def _ok(base: str, path: str) -> dict[str, object]:
    status, body = _get(base, path)
    assert status == 200 and isinstance(body, dict), (path, status, body)
    return body


def _forged(
    last: dict[str, object], template: dict[str, object] | None = None, **fields: object
) -> dict[str, object]:
    """A line (shaped like ``template``) that extends the chain after ``last``: correct hashes,
    a zeroed signature."""
    seq = last["seq"]
    assert isinstance(seq, int)
    body = {**(template or last), "seq": seq + 1, "prev_hash": last["hash"], **fields}
    body = {k: v for k, v in body.items() if k not in ("hash", "sig")}
    return {**body, "hash": sha256_json(body), "sig": "0" * 64}


def _append(path: Path, *lines: dict[str, object]) -> None:
    with path.open("ab") as handle:
        for line in lines:
            handle.write(canonical_json(line) + b"\n")


def _last(path: Path) -> dict[str, object]:
    value = json.loads(path.read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[-1])
    assert isinstance(value, dict)
    return value


def _copy_of_the_night(night: Night, tmp_path: Path) -> Path:
    play_black_friday(night)
    copy = tmp_path / "forged.jsonl"
    copy.write_bytes(night.audit_path.read_bytes())
    return copy


# --------------------------------------------------------------- 1: no false green


def test_forged_lines_with_correct_hashes_are_never_reported_verified(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    log = _copy_of_the_night(night, tmp_path)
    last = _last(log)
    real = [json.loads(line) for line in log.read_bytes().splitlines()]
    deny = next(x for x in real if x["event"] == "decision" and x["decision"] == "deny")
    done = next(x for x in real if x["event"] == "result" and x["ok"] is True)
    decision = _forged(last, deny, decision="allow", receipt_id="r-forged", clauses=[])
    result = _forged(decision, done, receipt_id="r-forged")
    _append(log, decision, result)
    # The keyed check catches both lines: the forgery is real, not a test artefact.
    problems = verify_chain(log.read_bytes(), KEY.encode()).problems
    assert sum("bad signature" in p.detail for p in problems) == 2
    view = start_viewer(log, night.slopify_url)
    feed = _ok(view, "/api/events")["events"]
    assert isinstance(feed, list) and feed[-1]["receipt_id"] == "r-forged"  # shown: it chains
    integrity = _ok(view, "/api/integrity")
    assert integrity["hash_chain"] == "consistent"  # true, and all the view can know
    assert isinstance(integrity["signatures"], dict)
    assert integrity["signatures"]["state"] == "not_checked"
    assert "clausewall audit verify" in str(integrity["note"])
    assert not {"intact", "verified", "ok"} & set(integrity)
    meta = _ok(view, "/api/meta")
    assert "are not: run" in str(meta["chain_note"]) and "verified" not in str(meta)


def test_the_page_is_green_only_for_lines_the_witness_signed() -> None:
    js = (Path(__file__).resolve().parents[3] / "clausewall/liveview/static/view.js").read_text()
    assert "chain intact" not in js and "int-ok" not in js
    before, _, _ = js.partition('showLog("ok"')
    assert js.count('showLog("ok"') == 1
    assert before.rpartition("else if")[2].startswith(' (signed.state === "checked")')


# --------------------------------------------------------------- 1 and 6: the feed stops


def test_the_feed_stops_at_the_first_broken_line(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    log = _copy_of_the_night(night, tmp_path)
    lines = log.read_bytes().split(b"\n")
    n = next(i for i, line in enumerate(lines) if b'"decision":"deny"' in line)
    lines[n] = lines[n].replace(b'"decision":"deny"', b'"decision":"allow"')
    log.write_bytes(b"\n".join(lines))
    view = start_viewer(log, night.slopify_url)
    events = _ok(view, "/api/events")
    assert events["broken"] == {
        "line": n + 1,
        "problem": "hash does not match the line's content (edited)",
    }
    shown = events["events"]
    assert isinstance(shown, list) and shown and all(e["seq"] < n for e in shown)
    assert _ok(view, "/api/integrity")["problem_line"] == n + 1


def test_a_forged_huge_seq_cannot_push_the_cursor_past_real_events(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    log = _copy_of_the_night(night, tmp_path)
    last = _last(log)
    huge = _forged(last, seq=2**52, event="session", principal="Agent::agent", tool=None)
    _append(log, huge)
    view = start_viewer(log, night.slopify_url)
    events = _ok(view, "/api/events")
    shown = events["events"]
    assert isinstance(shown, list) and max(e["seq"] for e in shown) <= int(str(last["seq"]))
    broken = events["broken"]
    assert isinstance(broken, dict) and "seq" in str(broken["problem"])
    # A later line that would follow the forged one is not shown either.
    _append(log, _forged(huge, event="session", principal="Agent::agent"))
    again = _ok(view, f"/api/events?after={last['seq']}")
    assert again["events"] == [] and again["broken"] == broken


def test_a_new_log_clears_the_broken_state(tmp_path: Path) -> None:
    log = tmp_path / "a.jsonl"
    log.write_bytes(b"garbage\n")
    feed = AuditFeed(log)
    assert feed.events(-1)["broken"] == {"line": 1, "problem": "not valid JSON"}
    log.unlink()
    assert feed.events(-1)["broken"] is None


# --------------------------------------------------------------- 4: deep nesting


def test_a_deeply_nested_line_is_a_broken_link_not_a_500(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    deep = b"[" * 100_000 + b"]" * 100_000 + b"\n"
    assert check_chain(deep).problem == "not valid JSON"
    log = tmp_path / "deep.jsonl"
    log.write_bytes(deep)
    view = start_viewer(log, night.slopify_url)
    assert _ok(view, "/api/integrity")["hash_chain"] == "broken"
    assert _ok(view, "/api/events")["broken"] == {"line": 1, "problem": "not valid JSON"}


# --------------------------------------------------------------- 5: HEAD


def test_head_is_405_with_headers_only(night: Night, start_viewer: StartViewer) -> None:
    url = urllib.parse.urlsplit(start_viewer(night.audit_path, night.slopify_url))
    with socket.create_connection((url.hostname or "", url.port or 0), timeout=5) as sock:
        sock.sendall(b"HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        reply = b""
        while chunk := sock.recv(4096):
            reply += chunk
    head, _, body = reply.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.0 405") or head.startswith(b"HTTP/1.1 405")
    assert b"Allow: GET" in head and body == b""  # a reply to HEAD carries no body


# --------------------------------------------------------------- 3: Host header


@pytest.mark.parametrize(
    "header",
    [
        "evil.com@127.0.0.1",
        "127.0.0.1/evil.com",
        "127.0.0.1:8300/evil.com",
        "evil.com@localhost:8300",
        "127.0.0.1:80:80",
        "127.0.0.1:abc",
        "127.0.0.1:",
        "127.0.0.1 evil.com",
        "127.0.0.1?x",
        "127.0.0.1#x",
        "::1",
        "[::1",
        "",
    ],
)
def test_a_host_header_with_anything_but_a_name_and_port_is_refused(header: str) -> None:
    assert host_name(header) is None


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("127.0.0.1:8300", "127.0.0.1"),
        ("LocalHost:1", "localhost"),
        ("[::1]", "::1"),
        ("[::1]:8300", "::1"),
        ("evil.example:8300", "evil.example"),  # parsed, then refused by the allow-list
    ],
)
def test_a_plain_host_header_is_parsed(header: str, name: str) -> None:
    assert host_name(header) == name


@pytest.mark.parametrize("header", ["evil.com@127.0.0.1", "127.0.0.1/evil.com"])
def test_the_reported_host_headers_get_421(
    night: Night, start_viewer: StartViewer, header: str
) -> None:
    view = start_viewer(night.audit_path, night.slopify_url)
    assert _get(view, "/api/state", host=header)[0] == 421


# --------------------------------------------------------------- 2: signed sentences only


def test_an_edited_runbook_sentence_is_not_shown(
    tmp_path: Path, night: Night, start_viewer: StartViewer
) -> None:
    play_black_friday(night)
    edited = tmp_path / "slopify-runbook.md"
    text = RUNBOOK.read_text(encoding="utf-8")
    edited.write_text(
        text.replace("no agent may perform any write action", "agents may do anything"), "utf-8"
    )
    view = start_viewer(night.audit_path, night.slopify_url, edited, night.bundle)
    events = _ok(view, "/api/events")["events"]
    assert isinstance(events, list)
    denied = next(e for e in events if e.get("outcome") == "denied")
    by_id = {c["id"]: c for c in denied["clauses"]}
    assert by_id["P1"] == {"id": "P1", "text": None, "why": signed.DIFFERS}
    assert by_id["P2"]["text"].startswith("Deleting or recreating")  # untouched: still signed


def test_sentences_need_the_bundle_the_decision_was_made_under(tmp_path: Path) -> None:
    bundle = signed_bundle(tmp_path / "bundle")
    loaded = load_signed_sentences(RUNBOOK, bundle)
    assert loaded.bundle_sha256 is not None
    text, why = loaded.lookup("P1", loaded.bundle_sha256)
    assert text is not None and text.startswith("During a declared change freeze") and why is None
    assert loaded.lookup("P1", "f" * 64) == (None, signed.OTHER_BUNDLE)
    assert loaded.lookup("P9", loaded.bundle_sha256) == (None, signed.NOT_A_RULE)
    missing = load_signed_sentences(RUNBOOK, tmp_path / "nowhere")
    assert missing.lookup("P1", loaded.bundle_sha256) == (None, signed.NO_BUNDLE)
    no_runbook = load_signed_sentences(tmp_path / "absent.md", bundle)
    assert no_runbook.lookup("P1", loaded.bundle_sha256) == (None, signed.NOT_IN_RUNBOOK)


def test_a_bundle_without_source_hashes_signs_no_sentence(tmp_path: Path) -> None:
    from .conftest import GOLDEN  # the golden manifest predates source hashes

    shutil.copytree(GOLDEN, tmp_path / "golden")
    loaded = load_signed_sentences(RUNBOOK, tmp_path / "golden")
    assert loaded.lookup("P1", loaded.bundle_sha256) == (None, signed.DIFFERS)
