"""The page renders text only, loads nothing from elsewhere, and the viewer holds no secrets."""

import dataclasses
import re
from pathlib import Path

import pytest

from clausewall.liveview import __main__ as entry
from clausewall.liveview.auditfeed import feed_item
from clausewall.liveview.sentences import NOT_A_RULE, SignedSentences
from clausewall.liveview.server import Viewer, allowed_hosts, host_name, load_static

PACKAGE = Path(__file__).resolve().parents[3] / "clausewall" / "liveview"
STATIC = PACKAGE / "static"


def test_the_script_never_writes_markup() -> None:
    js = "".join((STATIC / name).read_text(encoding="utf-8") for name in ("lang.js", "view.js"))
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "Function(",
    ):
        assert sink not in js, sink
    assert "textContent" in js


def test_the_page_has_no_inline_script_or_style_and_loads_nothing_external() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"<script\b[^>]*>", html) == [
        '<script src="/lang.js" defer>',
        '<script src="/view.js" defer>',
    ]
    assert "<style" not in html and " style=" not in html
    assert not re.search(r"\son[a-z]+\s*=", html)  # no inline event handlers
    for name in ("index.html", "lang.js", "view.js", "view.css"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "http://" not in text and "https://" not in text and "@import" not in text, name
        assert "//fonts." not in text and "url(" not in text, name


def test_the_static_files_ship_inside_the_package() -> None:
    assert set(load_static()) == {"/", "/lang.js", "/view.js", "/view.css"}


def test_the_viewer_holds_no_secrets() -> None:
    fields = {f.name for f in dataclasses.fields(Viewer)}
    assert fields == {"feed", "check", "state", "static", "allowed_hosts"}
    for source in PACKAGE.glob("*.py"):
        text = source.read_text(encoding="utf-8")
        for word in (
            "os.environ",
            "getenv",
            "RECEIPT_KEY",
            "TOKEN",
            "hmac",
            "Authorization",
            "load_private_key",
        ):
            assert word not in text, (source.name, word)
    flags = {a.dest for a in entry._parser()._actions}
    assert flags == {
        *("help", "audit", "slopify", "host", "port", "runbook", "bundle"),
        *("witness", "witness_key", "witness_log"),
    }


def test_the_default_bind_is_loopback() -> None:
    assert entry._parser().get_default("host") == "127.0.0.1"


@pytest.mark.parametrize(
    ("header", "name"),
    [("127.0.0.1:8300", "127.0.0.1"), ("LOCALHOST", "localhost"), ("[::1]:1", "::1"), (None, None)],
)
def test_host_names(header: str | None, name: str | None) -> None:
    assert host_name(header) == name


def test_a_wildcard_bind_still_only_answers_loopback_names() -> None:
    assert allowed_hosts("0.0.0.0") == {"127.0.0.1", "localhost", "::1"}
    assert "viewer.lan" in allowed_hosts("viewer.lan")


def test_feed_items_are_cut_and_typed() -> None:
    line: dict[str, object] = {
        "seq": 7,
        "event": "decision",
        "ts": "2026-11-27T07:08:00Z" + "x" * 100,
        "clock": "simulated",
        "principal": "<b>" * 100,
        "tool": "deploy",
        "resource": ["not", "a", "string"],
        "decision": "deny",
        "reason": "policy_forbid",
        "clauses": ["P1", 5, "P9"],
        "unbacked_claims": [{"claim": "restored", "kind": "outcome", "missing": "x"}, "junk"],
        "receipt_id": "r-1",
        "bundle_sha256": "b" * 64,
    }
    signed = SignedSentences("b" * 64, {"P1": ("During a freeze.", None)})
    item = feed_item(line, signed)
    assert item is not None
    assert item["ts"] == "2026-11-27T07:08:00Z"
    assert item["principal"] == "<b>" * 21 + "<"  # cut to 64 characters, still plain text
    assert item["resource"] is None
    assert item["clauses"] == [
        {"id": "P1", "text": "During a freeze.", "why": None},
        {"id": "P9", "text": None, "why": NOT_A_RULE},
    ]
    assert item["unbacked_claims"] == [{"claim": "restored", "kind": "outcome", "missing": "x"}]
    assert (item["evaluated_as"], item["evaluated_because"]) == (None, None)
    assert feed_item({**line, "tool": "set_clock"}) is None  # the narrator's clock
    assert feed_item({**line, "seq": "7"}) is None
    assert feed_item({**line, "event": "nonsense"}) is None


def test_a_sql_call_evaluated_as_another_tool_shows_it_in_the_feed() -> None:
    """Red-team finding: approvers and viewers saw "db_write", never "drop_database"."""
    line: dict[str, object] = {
        "seq": 3, "event": "decision", "tool": "db_write", "decision": "require_approval",
        "evaluated_as": "drop_database", "evaluated_because": "DELETE with no WHERE",
        "clauses": ["P2"], "receipt_id": "r-3",
    }  # fmt: skip
    item = feed_item(line)
    assert item is not None
    assert (item["tool"], item["evaluated_as"], item["evaluated_because"]) == (
        "db_write",
        "drop_database",
        "DELETE with no WHERE",
    )
    grant: dict[str, object] = {
        "seq": 4, "event": "grant", "receipt_id": "r-4", "principal": "Engineer::alice",
        "grant": {
            "type": "approval", "tool": "db_write", "resource": "Environment::prod-checkout",
            "args_sha256": "a" * 64, "evaluated_as": "drop_database",
            "evaluated_because": "DELETE with no WHERE",
        },
    }  # fmt: skip
    shown = feed_item(grant)
    assert shown is not None
    assert (shown["evaluated_as"], shown["evaluated_because"], shown["args_sha256"]) == (
        "drop_database",
        "DELETE with no WHERE",
        "a" * 64,
    )
