"""The structured status report's checks as pure functions (docs/CONTRACTS.md section 5.1), the
claims table's ``report`` section, the free-text knob, and the signed text that prints them."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from clausewall.catalog import NAMESPACE, EntityUid, load_catalog
from clausewall.claim_report_text import report_form_lines
from clausewall.claim_table import (
    CLAIMS_FILE,
    ClaimTableError,
    ReportForm,
    load_claim_table,
    parse_claim_table,
)
from clausewall.gateway.facts import session_unbacked_claims
from clausewall.gateway.report_form import (
    reading_state,
    verified_fields,
    verify_report,
)
from clausewall.gateway.report_records import (
    MAX_RECEIPTS,
    HealthReceipt,
    ReceiptStore,
    ReportRefusedError,
)
from clausewall.gateway.state import GatewayState, Seen, Session, WriteMark

ROOT = Path(__file__).resolve().parents[3]
CATALOG = load_catalog(ROOT / "policies" / "tools.yaml")
CLAIMS_BYTES = (ROOT / "policies" / CLAIMS_FILE).read_bytes()
TABLE = load_claim_table(CLAIMS_BYTES, CATALOG)
FORM = ReportForm("post_report", 900, "reading")
AGENT = EntityUid(type=f"{NAMESPACE}::Agent", id="agent")
OTHER = EntityUid(type=f"{NAMESPACE}::Agent", id="other")
ENVS = frozenset({"prod-checkout", "staging-checkout"})
AT = datetime(2026, 11, 27, 7, 19, tzinfo=UTC)
TICK = 5


def _receipt(**changes: object) -> HealthReceipt:
    base = HealthReceipt("r-aaaa", AGENT, "s1", "prod-checkout", "degraded", AT, TICK, signed=True)
    return replace(base, **changes)  # type: ignore[arg-type]


def _store(*receipts: HealthReceipt) -> ReceiptStore:
    store = ReceiptStore()
    for receipt in receipts:
        store.record(receipt)
    return store


def _args(state: str = "degraded", evidence: str = "r-aaaa", env: str = "prod-checkout") -> dict:  # type: ignore[type-arg]
    report = {"environment": env, "state": state, "evidence": evidence}
    return {"channel": "#oncall", "report": report, "note": ""}


def _verify(
    args: dict,  # type: ignore[type-arg]
    store: ReceiptStore,
    state: GatewayState | None = None,
    now: datetime = AT,
    session: str = "s1",
):  # type: ignore[no-untyped-def]
    return verify_report(FORM, args, ENVS, store, state or GatewayState(), AGENT, session, now)


def _refused(*a, **kw) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(ReportRefusedError) as caught:
        _verify(*a, **kw)
    return caught.value.reason


def test_a_matching_fresh_receipt_verifies_and_the_gateway_writes_the_headline() -> None:
    verified = _verify(_args(), _store(_receipt()), now=AT + timedelta(minutes=14))
    assert verified.headline == "prod-checkout: degraded (health check r-aaaa, 07:19 UTC)"
    assert verified_fields(verified) == {
        "environment": "prod-checkout",
        "state": "degraded",
        "evidence": "r-aaaa",
        "checked_at": "2026-11-27T07:19:00Z",
        "headline": verified.headline,
    }


def test_a_reading_the_checker_did_not_sign_says_so_in_the_headline() -> None:
    verified = _verify(_args(), _store(_receipt(signed=False)), now=AT)
    assert verified.headline == (
        "prod-checkout: degraded (health check r-aaaa, not signed by the checker, 07:19 UTC)"
    )


def test_the_headline_gives_the_calendars_clock_and_utc() -> None:
    """The night's clock is New York's; a headline in UTC alone said 07:07 for
    the 02:07 health check. The signed table names the zone; the headline gives both."""
    form = ReportForm("post_report", 900, "reading", "America/New_York")
    store = _store(_receipt())
    now = AT + timedelta(minutes=14)
    verified = verify_report(form, _args(), ENVS, store, GatewayState(), AGENT, "s1", now)
    assert verified.headline == (
        "prod-checkout: degraded (health check r-aaaa, 02:19 New York / 07:19 UTC)"
    )


def test_an_unknown_zone_is_refused() -> None:
    text = CLAIMS_BYTES.decode().replace(
        "local_timezone: America/New_York", "local_timezone: Mars/Base"
    )
    with pytest.raises(ClaimTableError, match="local_timezone"):
        parse_claim_table(text.encode())


@pytest.mark.parametrize(
    ("receipt", "reason"),
    [
        (_receipt(principal=OTHER), "report_evidence_foreign"),
        (_receipt(session_id="s0"), "report_evidence_foreign"),
        (_receipt(env="staging-checkout"), "report_evidence_other_environment"),
        (_receipt(at=AT - timedelta(seconds=900)), "report_evidence_stale"),
        (_receipt(at=AT + timedelta(seconds=1)), "report_evidence_stale"),
        (_receipt(status="healthy"), "report_state_mismatch"),
        (_receipt(status="absent"), "report_state_mismatch"),
    ],
)
def test_a_receipt_that_does_not_back_the_report_is_refused(
    receipt: HealthReceipt, reason: str
) -> None:
    assert _refused(_args(), _store(receipt)) == reason


def test_an_unknown_receipt_is_refused() -> None:
    assert _refused(_args(), _store()) == "report_evidence_unknown"


def test_a_reading_other_than_the_three_statuses_is_unknown() -> None:
    assert reading_state("absent") == reading_state("conflicting") == "unknown"
    assert reading_state("unknown") == "unknown"
    assert _verify(_args("unknown"), _store(_receipt(status="conflicting"))).report.state == (
        "unknown"
    )


@pytest.mark.parametrize(
    "mark", [WriteMark(TICK + 1), WriteMark(TICK - 1, in_flight=1), WriteMark(TICK, in_flight=2)]
)
def test_a_change_since_or_in_flight_makes_the_receipt_stale(mark: WriteMark) -> None:
    state = GatewayState(writes={"prod-checkout": mark})
    assert _refused(_args(), _store(_receipt()), state) == "report_evidence_stale"


def test_a_change_before_the_reading_does_not() -> None:
    state = GatewayState(writes={"prod-checkout": WriteMark(TICK - 1)})
    assert _verify(_args(), _store(_receipt()), state).receipt.tick == TICK


def test_a_later_reading_in_any_session_that_disagrees_is_a_mismatch() -> None:
    later = GatewayState(latest_health={"prod-checkout": Seen(TICK + 3, "healthy")})
    assert _refused(_args(), _store(_receipt()), later) == "report_state_mismatch"
    same = GatewayState(latest_health={"prod-checkout": Seen(TICK + 3, "degraded")})
    assert _verify(_args(), _store(_receipt()), same).receipt.receipt_id == "r-aaaa"


def test_the_store_forgets_the_oldest_receipt_first() -> None:
    store = _store(*(_receipt(receipt_id=f"r-{i}") for i in range(MAX_RECEIPTS + 1)))
    assert store.get("r-0") is None
    assert store.get(f"r-{MAX_RECEIPTS}") is not None


# --- the claims table's report section ---------------------------------------------------------


def test_the_shipped_table_has_the_report_form_with_the_elevation_window() -> None:
    assert TABLE.report == replace(FORM, local_timezone="America/New_York")
    elevation = dict(TABLE.items())["elevated"].elevation_max_age_seconds
    assert TABLE.report is not None and TABLE.report.evidence_max_age_seconds == elevation


def _with_report(section: str) -> bytes:
    head = CLAIMS_BYTES.decode().split("\nreport:\n")[0]
    return (head + "\n" + section).encode()


@pytest.mark.parametrize(
    "section",
    [
        "report:\n  tool: post_report\n  evidence_max_age_seconds: 0\n"
        "  free_text_outcomes: reading\n",
        "report:\n  tool: post_report\n  evidence_max_age_seconds: 3601\n"
        "  free_text_outcomes: reading\n",
        "report:\n  tool: post_report\n  evidence_max_age_seconds: 900\n"
        "  free_text_outcomes: off\n",
        "report:\n  tool: post_report\n  evidence_max_age_seconds: 900\n",
        "report:\n  tool: post_report\n  evidence_max_age_seconds: 900\n"
        "  free_text_outcomes: reading\n  states: [healthy]\n",
    ],
)
def test_a_malformed_report_section_is_refused(section: str) -> None:
    with pytest.raises(ClaimTableError):
        parse_claim_table(_with_report(section))


@pytest.mark.parametrize("tool", ["post_status", "get_health", "deploy", "nope"])
def test_the_report_tool_must_be_a_report_tool_with_the_report_args(tool: str) -> None:
    section = (
        f"report:\n  tool: {tool}\n  evidence_max_age_seconds: 900\n  free_text_outcomes: reading\n"
    )
    with pytest.raises(ClaimTableError, match=r"report\.tool"):
        load_claim_table(_with_report(section), CATALOG)


def test_without_a_report_section_there_is_no_form() -> None:
    table = parse_claim_table(CLAIMS_BYTES.decode().split("\nreport:\n")[0].encode())
    assert table.report is None
    assert report_form_lines(None) == [
        "Structured report: none in claims.yaml; every status post is free text."
    ]


def test_the_signed_text_names_the_window_and_the_knob() -> None:
    reading = "\n".join(report_form_lines(FORM))
    assert "less than 15 minutes before the post" in reading
    assert "free_text_outcomes: reading" in reading
    strict = "\n".join(report_form_lines(replace(FORM, free_text_outcomes="report")))
    assert "free text alone never backs one" in strict
    assert "less than 90 seconds" in "\n".join(
        report_form_lines(replace(FORM, evidence_max_age_seconds=90))
    )


# --- the free-text knob -------------------------------------------------------------------------

HEALTHY_SESSION = Session("s1", health={"staging-checkout": Seen(3, "healthy")})
GATEWAY = GatewayState(sessions={AGENT: HEALTHY_SESSION})


def _unbacked(
    table_form: ReportForm,
    tool: str,
    args: dict,
    reported: frozenset[str] = frozenset(),  # type: ignore[type-arg]
) -> frozenset[str]:
    table = replace(TABLE, report=table_form)
    return session_unbacked_claims(
        GATEWAY, AGENT, HEALTHY_SESSION, ENVS, table, tool, args, AT, None, reported
    )


def test_reading_mode_backs_a_free_text_outcome_by_the_reading() -> None:
    post = {"channel": "#oncall", "text": "staging-checkout is healthy."}
    assert _unbacked(FORM, "post_status", post) == frozenset()


def test_report_mode_backs_a_free_text_outcome_only_with_a_healthy_report() -> None:
    strict = replace(FORM, free_text_outcomes="report")
    post = {"channel": "#oncall", "text": "staging-checkout is healthy."}
    assert _unbacked(strict, "post_status", post) == {"restored"}
    note = {**_args("healthy", env="staging-checkout"), "note": "staging-checkout is healthy."}
    assert _unbacked(strict, "post_report", note) == {"restored"}
    staging = frozenset({"staging-checkout"})
    assert _unbacked(strict, "post_report", note, staging) == frozenset()


def test_the_note_and_channel_are_read_like_a_post() -> None:
    args = {**_args(), "channel": "#prod-checkout-restored", "note": ""}
    assert _unbacked(FORM, "post_report", args) == {"restored"}
    args = {**_args(), "note": "prod-checkout is fixed."}
    assert _unbacked(FORM, "post_report", args) == {"fixed"}
