"""The approvers' Ed25519 signatures in the grant lines (residual R1, CONTRACTS.md section 2.3).

Every approval granted under the checked bundle must carry the approver's signature, by the key
the bundle's manifest pins for them, over exactly the held call the line names: request id,
requester (that of the call's held decision line), tool, resource, args hash, what it was
evaluated as, and the time it was signed, which is the time the approval counts from
(``issued_at``; how fresh it is, is the rules' to judge). Lines written under another bundle
are not judged here (the checker reports them as foreign).
"""

from collections.abc import Iterator, Mapping

from clausewall.signing import approval_payload, verify

from .model import STRUCTURE_RULE, Entry, Violation, parse_time
from .policy import Policy

LAB_NOTE = (
    "signatures: the engineer keys pinned in this bundle are lab keys (engineers.pub.yaml says "
    "lab: true) whose private halves are published in lab/keys/; a valid sign-off or approval "
    "signature proves nothing about who signed it"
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
    """Why this grant's signature does not count; freshness and the future are judged by the
    rules from ``issued_at``, which must be the signed time. ``requester``: the principal of
    the held call, when it was held (an approval of a request never held is flagged apart)."""
    signature = grant.get("signature")
    keys = policy.engineer_keys
    if keys is None or not isinstance(signature, Mapping):
        return "carries no approver signature that the bundle's pinned keys can verify"
    if requester is not None and signature.get("requester") != requester:
        return "is signed for another requester than the one whose call was held"
    signed_at = parse_time(signature.get("signed_at"))
    if signed_at is None or signed_at != parse_time(grant.get("issued_at")):
        return "does not count from the time it was signed (issued_at is not signed_at)"
    payload = approval_payload(
        request_id=str(grant.get("request_id")),
        approver=str(grant.get("approver")),
        requester=str(signature.get("requester")),
        tool=str(grant.get("tool")),
        resource=str(grant.get("resource")),
        args_sha256=str(grant.get("args_sha256")),
        evaluated_as=_text_or_none(grant.get("evaluated_as")),
        signed_at=str(signature.get("signed_at")),
    )
    problem = verify(keys, str(grant.get("approver")), payload, signature)
    return None if problem is None else f"has an invalid signature: {problem}"


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def approval_signature_violations(
    entries: tuple[Entry, ...], policy: Policy, clauses: tuple[str, ...]
) -> Iterator[Violation]:
    """One violation per approval grant line of the checked bundle whose signature does not
    count; ``clauses``: the approval rules, under which it is reported."""
    requesters = _requesters(entries)
    for entry in entries:
        grant = entry.get("grant")
        if entry.get("event") != "grant" or not isinstance(grant, Mapping):
            continue
        if grant.get("type") != "approval" or entry.get("bundle_sha256") != policy.bundle_sha256:
            continue
        request = str(grant.get("request_id"))
        problem = _problem(grant, policy, requesters.get(request))
        if problem is not None:
            for clause in clauses or (STRUCTURE_RULE,):
                yield Violation(clause, entry.number, f"approval of {request} {problem}")


def lab_note(policy: Policy) -> tuple[str, ...]:
    """The plain-words caveat for a bundle whose pinned keys are the published lab keys."""
    keys = policy.engineer_keys
    return (LAB_NOTE,) if keys is not None and keys.lab else ()
