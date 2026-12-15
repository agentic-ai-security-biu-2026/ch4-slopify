"""Shared fixtures: the golden bundle and a factory for small sealed bundles in tmp_path."""

import json
import re
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clausewall.bundle import (
    BASELINE_CLAUSE,
    CLAIMS,
    MANIFEST,
    POLICIES,
    Bundle,
    load_bundle,
    seal_bundle,
)
from clausewall.canonical import sha256_json
from clausewall.catalog import EntityUid
from clausewall.claim_table import CLAIMS_FACT
from clausewall.claim_types import ClaimTable
from clausewall.gateway.claims_reading import find_claims
from clausewall.gateway.report_reading import normalize
from clausewall.gateway.state import (
    PLATFORM_TARGET,
    CallEnd,
    GatewayState,
    HeldCall,
    begin_call,
    finish_call,
)

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "bundle"
PARAMETERS = {"approval_max_age_seconds": 1800}
SIGNOFF = {"status": "approved", "signed_by": "carol", "signed_at": "2026-12-13T09:00:00Z"}
_ID_AND_CLAUSE = re.compile(r'@id\("([^"]*)"\)\s*@clause\("([^"]*)"\)')

BundleFactory = Callable[..., tuple[Path, str]]


def signed_rules(policies: str) -> dict[str, object]:
    """Manifest ``rules`` approving every runbook clause that ``policies`` cite (test-only)."""
    rules: dict[str, list[str]] = {}
    for policy_id, clause in _ID_AND_CLAUSE.findall(policies):
        if clause != BASELINE_CLAUSE:
            rules.setdefault(clause, []).append(policy_id)
    return {
        c: {"parsed_by": "manual", "policies": ids, "signoff": SIGNOFF} for c, ids in rules.items()
    }


def golden_pin() -> str:
    return sha256_json(json.loads((GOLDEN / MANIFEST).read_text(encoding="utf-8")))


@pytest.fixture(scope="session")
def golden_bundle() -> Bundle:
    return load_bundle(GOLDEN, golden_pin())


@pytest.fixture
def make_bundle(tmp_path: Path) -> BundleFactory:
    """Copy the golden bundle, overwrite the given files, seal it; return (directory, pin).

    New policies come with manifest ``rules`` that sign off every clause they cite; if they do
    not read ``context.unbacked_claims``, the claims table goes too (the loader's invariant).
    """

    def build(files: dict[str, str] | None = None) -> tuple[Path, str]:
        files = files or {}
        directory = tmp_path / "bundle"
        shutil.copytree(GOLDEN, directory)
        for name, text in files.items():
            (directory / name).write_text(text, encoding="utf-8")
        if POLICIES in files and CLAIMS_FACT not in files[POLICIES] and CLAIMS not in files:
            (directory / CLAIMS).unlink()
        rules = {"rules": signed_rules(files[POLICIES])} if POLICIES in files else None
        return directory, seal_bundle(directory, PARAMETERS, rules)

    return build


# --- gateway state helpers (rule P4 evidence, held requests) -----------------------------------

AGENT_UID = EntityUid(type="Slopify::Agent", id="agent")
HELD_AT = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def held(tool: str = "delete_environment", env: str = "prod-checkout") -> HeldCall:
    """A held call as the gateway would record it."""
    return HeldCall(
        requester="Agent::agent",
        tool=tool,
        resource=f"Environment::{env}",
        tier="production",
        args=f'{{"env":"{env}"}}',
        args_truncated=False,
        args_sha256=sha256_json({"env": env}),
        held_at=HELD_AT,
        policy_ids=("P2-two-approvers",),
        clauses=("P2",),
    )


def run_call(
    state: GatewayState,
    tool: str,
    env: str = PLATFORM_TARGET,
    *,
    writes: bool = False,
    ok: bool = True,
    config: str | None = None,
    passed: bool = False,
    running: str | None = None,
    health: str | None = None,
    listing: dict[str, str] | None = None,
    principal: EntityUid = AGENT_UID,
    session_id: str = "s-1",
) -> GatewayState:
    """One call let through and finished, as ``tool_call._execute`` records it. ``health``: a
    ``get_health`` status for ``env``; ``listing``: a ``list_environments`` status per env;
    ``running``: the config the checker saw after a change (default: the one sent)."""
    state, started = begin_call(state, principal, env, writes)
    readings = tuple(sorted((listing or {}).items()))
    readings += () if health is None else ((env, health),)
    seen = config if writes and running is None else running
    end = CallEnd(tool, env, started, writes, ok, config, passed, readings, seen)
    return finish_call(state, principal, session_id, end)


def claims_in(text: str, table: ClaimTable) -> frozenset[str]:
    """Claim ids of ``table`` with at least one phrase occurrence said as a claim in ``text``."""
    return frozenset(claim.claim_id for claim in find_claims(normalize(text), table))
