"""The signed statement of a rule, and its Ed25519 sign-off (residual R1, finding P4).

An engineer cannot really read 2,000 words of claims table before signing. What is signed is a
short statement: the clause line (the runbook's file name, the line and the hash of the
sentence), the summary, every assumed line, then the sha256 of the detail, for rule P4 of the
claims table, and for a rule that reaches a SQL re-read of the shared definitions
(``clausewall.signoff_text.definitions``: how SQL is read and how a re-read call is decided, signed
once per bundle, not once per rule). About ten lines are read; the detail is still bound,
because changing one word of it changes its hash and so the statement. It is shown whole on
request (``clausewall signoff <clause> --full``).

Where the clause stands is bound by the runbook's file name, not its path: the same files
compiled from a copied folder (``--policies-dir``) keep their sign-offs. A clause moved to
another line or another runbook file is stale.

``signature_problem`` is the second half of the sign-off check (``signoff_problem`` is the
first: the stored back-translation is exactly today's). It is None only when the stored
signature is the signer's, by the key pinned in ``engineers.pub.yaml``, over exactly today's
statement, position and status.
"""

from clausewall.canonical import sha256_hex
from clausewall.catalog import Catalog
from clausewall.compiler.ir import AnyRule, SignatureRecord, Signoff
from clausewall.signing import EngineerKeys, definitions_payload, signoff_payload, verify
from clausewall.signoff_text.backtranslate import BackTranslation, runbook_name
from clausewall.signoff_text.definitions import definitions_text

BOUND_HEAD = "Bound by sha256, not shown (`clausewall signoff {clause} --full` prints it):"
UNSIGNED = "unsigned: the sign-off carries no Ed25519 signature; sign it with `clausewall signoff`"


def _digest(lines: tuple[str, ...]) -> str:
    return sha256_hex(("\n".join(lines) + "\n").encode("utf-8"))


def signed_statement(clause_id: str, parts: BackTranslation) -> str:
    """The text an engineer reads and signs for one rule (module docstring)."""
    bound = [f"  Detail: {_digest(parts.detail)}"]
    if parts.claims:
        bound.append(f"  Claims table: {_digest(parts.claims)}")
    if parts.definitions:
        bound.append(f"  Definitions: {parts.definitions}")
    return "\n".join([*parts.head, BOUND_HEAD.format(clause=clause_id), *bound]) + "\n"


def statement_sha256(statement: str) -> str:
    return sha256_hex(statement.encode("utf-8"))


def payload_for(rule: AnyRule, signoff: Signoff, statement_digest: str) -> dict[str, object]:
    """What a sign-off of ``rule`` signs: the statement's hash, where the clause stands, the
    hash of its sentence, the status, the signer and the time."""
    return signoff_payload(
        clause_id=rule.clause_id,
        file=runbook_name(rule.source.file),
        line=rule.source.line,
        source_sha256=rule.source.sha256,
        statement_sha256=statement_digest,
        status=signoff.status,
        signed_by=signoff.signed_by,
        signed_at=signoff.signed_at,
    )


def signature_problem(rule: AnyRule, statement: str, keys: EngineerKeys | None) -> str | None:
    """None only when ``rule``'s sign-off is signed by its signer's pinned key over exactly
    ``statement`` (today's); a pending sign-off is ``signoff_problem``'s to report."""
    signoff = rule.signoff
    if not isinstance(signoff, Signoff):
        return None
    if signoff.signature is None or signoff.statement_sha256 is None:
        return UNSIGNED
    if keys is None:
        return "no engineer public keys (engineers.pub.yaml) to verify the signature against"
    digest = statement_sha256(statement)
    if signoff.statement_sha256 != digest:
        return "stale: the signed statement is not today's; read it again and sign"
    problem = verify(
        keys,
        signoff.signed_by,
        payload_for(rule, signoff, digest),
        signoff.signature.model_dump(),
    )
    return None if problem is None else f"signature invalid: {problem}"


def signature_record(record: dict[str, str]) -> SignatureRecord:
    return SignatureRecord.model_validate(record)


DEFINITIONS_UNSIGNED = (
    "the shared definitions it binds are not signed: sign them once with "
    "`clausewall signoff --definitions --as <engineer>`"
)


def definitions_payload_for(signoff: Signoff, digest: str) -> dict[str, object]:
    return definitions_payload(
        definitions_sha256=digest,
        status=signoff.status,
        signed_by=signoff.signed_by,
        signed_at=signoff.signed_at,
    )


def definitions_problem(
    signoff: Signoff | None,
    catalog: Catalog,
    keys: EngineerKeys | None,
    engineers: tuple[str, ...],
) -> str | None:
    """None only when the definitions are approved, over exactly today's text, by an inventory
    engineer whose pinned key signed exactly its sha256."""
    if signoff is None:
        return DEFINITIONS_UNSIGNED
    text = definitions_text(catalog)
    digest = statement_sha256(text)
    if signoff.status != "approved":
        return f"the shared definitions it binds were {signoff.status}"
    if signoff.back_translation != text or signoff.statement_sha256 != digest:
        return "the shared definitions it binds changed since sign-off; read them and sign again"
    if signoff.signed_by not in engineers:
        return f"the definitions were signed by {signoff.signed_by!r}, not an inventory engineer"
    if signoff.signature is None:
        return DEFINITIONS_UNSIGNED
    if keys is None:
        return "no engineer public keys (engineers.pub.yaml) to verify the definitions against"
    problem = verify(
        keys,
        signoff.signed_by,
        definitions_payload_for(signoff, digest),
        signoff.signature.model_dump(),
    )
    return None if problem is None else f"definitions signature invalid: {problem}"
