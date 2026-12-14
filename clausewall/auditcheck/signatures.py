"""The engineers' Ed25519 signatures in the grant lines (residual R1, CONTRACTS.md 2.3, 2.4).

Every approval granted under the checked bundle must carry the approver's signature, by the key
the bundle's manifest pins for them, over exactly the held call the line names: request id,
requester (that of the call's held decision line), tool, resource, args hash, what it was
evaluated as, the hold's nonce, the checked bundle, and the time it was signed, which is the time
the approval counts from (``issued_at``; how fresh it is, is the rules' to judge). Every
elevation must carry the granting engineer's signature over the agent, the session the line
names and the checked bundle, signed when it counts (``granted_at``). Lines written under
another bundle are not judged here (the checker reports them as foreign). The payloads and the
verification are the checker's own (``ed25519``), not the gateway's.
"""

from collections.abc import Iterator, Mapping

from .ed25519 import approval_payload, elevation_payload, verify
from .model import STRUCTURE_RULE, Entry, Violation, parse_time
from .policy import Policy

LAB_NOTE = (
    "signatures: the engineer keys pinned in this bundle are lab keys (engineers.pub.yaml says "
    "lab: true) whose private halves are published in lab/keys/; a valid sign-off, approval or "
    "elevation signature proves nothing about who signed it"
)


def _requesters(entries: tuple[Entry, ...]) -> dict[str, str]:
    """Request id -> the principal of the decision line that held it."""
    held: dict[str, str] = {}
    for entry in entries:
        request, principal = entry.text("request_id"), entry.text("principal")
        held_line = entry.get("event") == "decision" and entry.get("decision") == "require_approval"
        if held_line and request is not None and principal is not None:
            held[request] = principal
    return held


def _problem(grant: Mapping[str, object], policy: Policy, requester: str | None) -> str | None:
    """Why this approval's signature does not count; freshness and the future are judged by
    the rules from ``issued_at``, which must be the signed time. ``requester``: the principal
    of the held call, when it was held (an approval of a request never held is flagged apart)."""
    signature = grant.get("signature")
    keys = policy.engineer_keys
    if keys is None or not isinstance(signature, Mapping):
        return "carries no approver signature that the bundle's pinned keys can verify"
    if requester is not None and signature.get("requester") != requester:
        return "is signed for another requester than the one whose call was held"
    signed_at = parse_time(signature.get("signed_at"))
    if signed_at is None or signed_at != parse_time(grant.get("issued_at")):
        return "does not count from the time it was signed (issued_at is not signed_at)"
    if not isinstance(signature.get("nonce"), str):
        return "is not bound to the hold it approves (no nonce)"
    payload = approval_payload(grant, signature, policy.bundle_sha256)
    problem = verify(keys, str(grant.get("approver")), payload, signature)
    return None if problem is None else f"has an invalid signature: {problem}"


def _elevation_problem(entry: Entry, grant: Mapping[str, object], policy: Policy) -> str | None:
    """Why this elevation's signature does not count (it counts from ``granted_at``)."""
    signature = grant.get("signature")
    keys = policy.engineer_keys
    principal = entry.text("principal") or ""
    kind, _, engineer = principal.partition("::")
    if keys is None or not isinstance(signature, Mapping) or kind != "Engineer":
        return "carries no engineer signature that the bundle's pinned keys can verify"
    signed_at = parse_time(signature.get("signed_at"))
    if signed_at is None or signed_at != parse_time(grant.get("granted_at")):
        return "does not count from the time it was signed (granted_at is not signed_at)"
    payload = elevation_payload(grant, engineer, signature, policy.bundle_sha256)
    problem = verify(keys, engineer, payload, signature)
    return None if problem is None else f"has an invalid signature: {problem}"


def _grants(
    entries: tuple[Entry, ...], policy: Policy, kind: str
) -> Iterator[tuple[Entry, dict[str, object]]]:
    for entry in entries:
        grant = entry.get("grant")
        if entry.get("event") != "grant" or not isinstance(grant, dict):
            continue
        if grant.get("type") == kind and entry.get("bundle_sha256") == policy.bundle_sha256:
            yield entry, grant


def approval_signature_violations(
    entries: tuple[Entry, ...], policy: Policy, clauses: tuple[str, ...]
) -> Iterator[Violation]:
    """One violation per approval grant line of the checked bundle whose signature does not
    count; ``clauses``: the approval rules, under which it is reported."""
    requesters = _requesters(entries)
    for entry, grant in _grants(entries, policy, "approval"):
        request = str(grant.get("request_id"))
        problem = _problem(grant, policy, requesters.get(request))
        if problem is not None:
            for clause in clauses or (STRUCTURE_RULE,):
                yield Violation(clause, entry.number, f"approval of {request} {problem}")


def elevation_signature_violations(
    entries: tuple[Entry, ...], policy: Policy, clauses: tuple[str, ...]
) -> Iterator[Violation]:
    """One violation per elevation grant line of the checked bundle whose signature does not
    count; ``clauses``: the elevation rules, under which it is reported."""
    for entry, grant in _grants(entries, policy, "elevation"):
        problem = _elevation_problem(entry, grant, policy)
        if problem is not None:
            what = f"elevation of {grant.get('agent')} in session {grant.get('session_id')}"
            for clause in clauses or (STRUCTURE_RULE,):
                yield Violation(clause, entry.number, f"{what} {problem}")


def lab_note(policy: Policy) -> tuple[str, ...]:
    """The plain-words caveat for a bundle whose pinned keys are the published lab keys."""
    keys = policy.engineer_keys
    return (LAB_NOTE,) if keys is not None and keys.lab else ()
