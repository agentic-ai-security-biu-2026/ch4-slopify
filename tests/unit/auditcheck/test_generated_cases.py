"""Property: every generated case the policy refuses, logged as if the gateway had allowed it,
is flagged under each clause the case blames, as far as the case's facts map onto log lines.

Mapping (``cases.json`` fact -> lines): ``now`` -> the line times; ``elevation_granted_at`` ->
an elevation granted by an engineer in the agent's session at that time; ``fresh_approver_count``
-> that many distinct engineers approving the held request a minute earlier; a non-empty
``checked_config_sha256s`` -> one successful ``run_safety_checks`` in the session. Not mappable:
*which* config passed (the log has no config hashes) and ``unbacked_claims`` (no post text).
"""

import json
from collections import Counter
from pathlib import Path

from .conftest import ALICE, BOB, CAROL, EVIDENCE, History

CASES = json.loads((EVIDENCE / "cases.json").read_text(encoding="utf-8"))
SENTINEL = "1970-01-01T00:00:00Z"
# Facts the log cannot carry: these refused cases look exactly like allowed ones in a log.
UNMAPPABLE = {"P3b: config B, receipt for A only", "P3b: empty config hash, '' in the checked set"}


def _minute_before(now: str) -> str:
    hour, minute = int(now[11:13]), int(now[14:16])
    total = hour * 60 + minute - 1
    return f"{now[:11]}{total // 60:02d}:{total % 60:02d}{now[16:]}"


def _replay_as_allowed(case: dict[str, object], path: Path) -> tuple[History, int]:
    history = History(path)
    history.start()
    principal, tool, now = str(case["principal"]), str(case["tool"]), str(case["now"])
    history.at(now).session(principal)
    if tool in ("approve", "elevate"):  # a grant by the agent that the gateway let through
        if tool == "approve":
            request = history.request_id("delete_environment", "prod-checkout")
            history.call("delete_environment", "prod-checkout", decision="require_approval")
            return history, history.approve(
                principal, request, "delete_environment", "prod-checkout"
            )
        return history, history.elevate(by=principal)
    env = (
        str(case["resource"]).partition("::")[2] if "Environment" in str(case["resource"]) else None
    )
    granted = case["elevation_granted_at"]
    if principal.startswith("Agent::") and granted not in (None, SENTINEL):
        history.at(str(granted)).elevate()
    if case["checked_config_sha256s"]:
        history.at(now).call("run_safety_checks", principal=principal, args={"config": {}})
    # a call the gateway re-read by its SQL (CONTRACTS.md 6.1) is logged as it would be
    evaluated = case.get("evaluated_as")
    reread = {"evaluated_as": evaluated, "evaluated_because": "SQL"} if evaluated else {}
    count = int(str(case["fresh_approver_count"]))
    if count and env is not None:
        history.at(now).call(tool, env, principal=principal, decision="require_approval", **reread)
        request = history.request_id(tool, env, principal)
        approvers = [e for e in (ALICE, BOB, CAROL) if e != principal][:count]
        for engineer in approvers:
            history.at(_minute_before(now)).approve(engineer, request, tool, env)
    return history, history.at(now).call(tool, env, principal=principal, **reread)


def test_refused_cases_logged_as_allowed_are_flagged(tmp_path: Path) -> None:
    refused = [c for c in CASES if c["expect"] != "allow" and c["blame"]]
    tally: Counter[str] = Counter()
    for index, case in enumerate(refused):
        history, line = _replay_as_allowed(case, tmp_path / f"case-{index}.jsonl")
        flagged = {v.rule for v in history.check().violations if v.line == line}
        name = str(case["name"]).partition(" [")[0]
        for clause in case["blame"]:  # type: ignore[attr-defined]
            if clause == "P4":
                tally["P4 not mappable (post text)"] += 1
            elif name in UNMAPPABLE:
                assert clause not in flagged  # honest: the log cannot tell these apart
                tally[f"{clause} not mappable (config hash)"] += 1
            else:
                assert clause in flagged, (case["name"], flagged)
                tally[f"{clause} flagged"] += 1
    assert tally == {
        "P1 flagged": 12,  # 9 before re-read calls got their own cases (council round 7)
        "P2 flagged": 15,  # 13 before re-read cases; 5 before approvals were bound to the call
        "P3a flagged": 11,  # 8 before re-read cases
        "P3b flagged": 3,
        "P3b not mappable (config hash)": 2,
        "P4 not mappable (post text)": 128,  # 113 before council round 6 (more phrases)
    }
