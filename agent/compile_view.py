"""Act 1 of the demo: the real compiler, run on temporary copies of ``policies/``, shown compactly.

Every line printed is a line of the compiler's own output, or a value read from what it just
wrote (the manifest's policy ids, the signed back-translation in ``signoff.json``), or a ``$``
command line, or a ``»`` narration line. Temporary paths are shown as ``<tmp>``.
``policies/`` itself is only read: every build writes into a fresh temporary directory.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

POLICIES = Path("policies")
RUNBOOK = POLICIES / "slopify-runbook.md"
SIGNOFF = POLICIES / "signoff.json"
WIDTH = 100
NARRATION = "»"

VAGUE_RULE = "- **P5** — Big changes need approval.\n"
STALE_CLAUSE = "P2"
STALE_FROM = "from two different engineers, neither of whom is the requester"
STALE_TO = "from one engineer, who is not the requester"
READ_BACK_CLAUSE = "P2"
READ_BACK_FALLBACK_LINES = 8
READ_BACK_LINE_CHARS = WIDTH - 4  # one screen line each: the full text is in signoff.json

Emit = Callable[[str], None]


@dataclass(frozen=True)
class Run:
    code: int
    lines: tuple[str, ...]


def clausewall_command() -> list[str]:
    """The project's CLI next to this interpreter (``.venv/bin``), else the one on PATH."""
    beside = Path(sys.executable).with_name("clausewall")
    found = str(beside) if beside.exists() else shutil.which("clausewall")
    if found is None:
        raise SystemExit("clausewall: command not found")
    return [found]


def _compile(root: Path, out: Path) -> Run:
    done = subprocess.run(
        [*clausewall_command(), "compile", "--out", str(out)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    text = (done.stdout + done.stderr).replace(str(root), "<tmp>")
    return Run(done.returncode, tuple(text.splitlines()))


def _copy_policies(tmp: Path) -> Path:
    """A writable copy of ``policies/`` (which may be a read-only mount, as in the container)."""
    root = tmp / "copy"
    shutil.copytree(POLICIES, root / "policies", copy_function=shutil.copyfile)
    for path in (root / "policies", *(root / "policies").rglob("*")):
        path.chmod(path.stat().st_mode | 0o200)
    return root


def _wrap(text: str, indent: str, more: str = "    ") -> list[str]:
    return textwrap.wrap(text, WIDTH, initial_indent=indent, subsequent_indent=indent + more)


def _block(lines: Sequence[str], clause: str) -> list[str]:
    """The lines of one clause's block: from ``P2 (file:line): ...`` to the blank line after."""
    start = next((i for i, line in enumerate(lines) if line.startswith(f"{clause} (")), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if not lines[i].strip()), len(lines))
    return list(lines[start:end])


def _sentence(header: str) -> str:
    """``P1 (policies/slopify-runbook.md:6): During ...`` -> ``During ...``."""
    return header.partition("): ")[2]


def _manifest_policies(bundle: Path) -> dict[str, list[str]]:
    rules = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["rules"]
    return {clause: list(rule["policies"]) for clause, rule in rules.items()}


def _summary_line(lines: Sequence[str], prefix: str) -> str | None:
    return next((line for line in lines if line.startswith(prefix)), None)


def read_back(block: Sequence[str]) -> list[str]:
    """The opening of a clause's back-translation from its compile block: the lines before a
    ``Detail`` heading if there is one (the summary), else the first few lines. The runbook
    sentence, the ``Clause … sha256`` provenance line and the ``sign-off:`` status are skipped."""
    if not block:
        return []
    text = [
        line.strip()
        for line in block[1:]
        if not line.strip().startswith(("sign-off:", f"Clause {block[0].split(' ', 1)[0]} ("))
    ]
    detail = next((i for i, line in enumerate(text) if line.startswith("Detail")), None)
    shown = text[:detail] if detail is not None else text[:READ_BACK_FALLBACK_LINES]
    return [
        textwrap.shorten(line, READ_BACK_LINE_CHARS, placeholder=" …") for line in shown if line
    ]


def show_read_back(emit: Emit, lines: Sequence[str], clause: str = READ_BACK_CLAUSE) -> None:
    shown = read_back(_block(lines, clause))
    if not shown:
        return
    emit(f"{NARRATION} The read-back an engineer approved for {clause}, in the compiler's words:")
    for line in shown:
        for part in _wrap(line, "    ", "  "):
            emit(part)


def show_build(emit: Emit, tmp: Path, gateway_pin: str | None, verbose: bool) -> None:
    root = _copy_policies(tmp / "build")
    emit("$ clausewall compile --out <tmp>/bundle        (on a copy of policies/)")
    run = _compile(root, root / "bundle")
    if verbose or run.code != 0:
        for line in run.lines:
            emit("  " + line)
        emit(f"  (exit {run.code})")
        if run.code != 0:
            return
    policies = _manifest_policies(root / "bundle")
    for clause, ids in policies.items():
        block = _block(run.lines, clause)
        signed = _summary_line([line.strip() for line in block], "sign-off: ")
        if not verbose:
            for line in _wrap(f'{clause:<4} "{_sentence(block[0])}"', "  ", " " * 6):
                emit(line)
            emit(f"       built: {', '.join(ids)}")
            emit(f"       {signed}")
    cases = _summary_line(run.lines, "cases: ")
    written = _summary_line(run.lines, "bundle written: ")
    if not verbose:
        emit(f"  {cases}")
        emit(f"  {written}")
    pin = written.rpartition("sha256 ")[2] if written else ""
    passed = cases.removeprefix("cases: ").split(" passed")[0] if cases else "?"
    total = sum(len(ids) for ids in policies.values())
    emit(
        f"{NARRATION} {len(policies)} signed rules compiled into {total} Cedar policies; "
        f"{passed} generated cases passed."
    )
    if gateway_pin:
        same = "the same pin" if gateway_pin == pin else "a DIFFERENT pin (run `make bundle`)"
        emit(f"{NARRATION} The gateway in this demo enforces sha256 {gateway_pin[:16]}…: {same}.")
    if not verbose:
        show_read_back(emit, run.lines)


def show_refusal(emit: Emit, tmp: Path, verbose: bool) -> None:
    root = _copy_policies(tmp / "vague")
    with (root / RUNBOOK).open("a", encoding="utf-8") as runbook:
        runbook.write(VAGUE_RULE)
    vague = VAGUE_RULE.partition("— ")[2].strip()
    emit(f'{NARRATION} A vague rule is added to a copy of the runbook as P5: "{vague}"')
    emit("$ clausewall compile --out <tmp>/bundle")
    run = _compile(root, root / "bundle")
    block = _block(run.lines, "P5")
    shown = block[1:] if verbose else [line for line in block if "refused:" in line or "[" in line]
    for line in shown:
        for part in [f"  {line}"] if verbose else _wrap(line.strip(), "  "):
            emit(part)
    emit(f"  {_summary_line(run.lines, 'NOT BUILT') or '(no NOT BUILT line)'}   (exit {run.code})")


def _signed_text(clause: str) -> tuple[str, list[str]]:
    """(signer, the back-translation they signed), from ``signoff.json``."""
    try:
        record = json.loads(SIGNOFF.read_text(encoding="utf-8"))[clause]
        return str(record["signed_by"]), str(record["back_translation"]).splitlines()
    except (OSError, KeyError, TypeError, ValueError):
        return "?", []


_TODAY = re.compile(r" \([^)]*\)")


def _first_sentence(line: str, limit: int = 76) -> str:
    """The line's first sentence without its parentheses, cut to ``limit``."""
    head = _TODAY.sub("", line).split(". ")[0].rstrip(".") + "."
    return head if len(head) <= limit else head[: limit - 1].rstrip(" ,") + "…"


def _keyed(lines: Sequence[str]) -> dict[tuple[str, str], str]:
    """Each line by (section, label): the section is "Summary" until a ``Detail`` heading, then
    "Detail"; the label is the text before the line's first colon ("Unless", "Where")."""
    keyed: dict[tuple[str, str], str] = {}
    section = "Summary"
    for raw in lines:
        line = raw.strip()
        if line.startswith("Detail"):
            section = "Detail"
        label, colon, _ = line.partition(":")
        if colon and not line.startswith("Clause "):
            keyed.setdefault((section, label), line)
    return keyed


def changed_lines(signed: Sequence[str], now: Sequence[str]) -> list[tuple[str, str]]:
    """(signed line, line compiled now) for each line of the same section and label whose
    text changed: a summary line beside a summary line, a detail line beside a detail line."""
    old, new = _keyed(signed), _keyed(now)
    return [(old[key], new[key]) for key in old if key in new and old[key] != new[key]]


def show_stale(emit: Emit, tmp: Path, verbose: bool) -> None:
    root = _copy_policies(tmp / "stale")
    runbook = root / RUNBOOK
    text = runbook.read_text(encoding="utf-8")
    if STALE_FROM not in text:
        emit(f"{NARRATION} skipped: the runbook no longer says {STALE_FROM!r}")
        return
    runbook.write_text(text.replace(STALE_FROM, STALE_TO, 1), encoding="utf-8")
    emit(f"{NARRATION} In another copy, a few words of signed rule {STALE_CLAUSE} change:")
    emit(f'{NARRATION}   "{STALE_FROM}"')
    emit(f'{NARRATION}   becomes "{STALE_TO}".')
    emit("$ clausewall compile --out <tmp>/bundle")
    run = _compile(root, root / "bundle")
    block = _block(run.lines, STALE_CLAUSE)
    if verbose:
        for line in block:
            emit("  " + line)
    else:
        new = [line.strip() for line in block[1:] if not line.strip().startswith("sign-off:")]
        signer, signed = _signed_text(STALE_CLAUSE)
        changed = changed_lines(signed, new)
        for old, now in changed:
            emit(f"  {'signed by ' + signer + ':':<20}{_first_sentence(old)}")
            emit(f"  {'compiles now to:':<20}{_first_sentence(now)}")
        if not changed:
            emit("  (no changed line to show beside the signed text; see --verbose)")
        status = _summary_line([line.strip() for line in block], "sign-off: ")
        for line in _wrap(str(status), "  "):
            emit(line)
    for line in _wrap(f"{_summary_line(run.lines, 'NOT BUILT')}   (exit {run.code})", "  "):
        emit(line)


def show_rules(gateway_pin: str | None, verbose: bool, emit: Emit = print) -> int:
    """Act 1: build, refusal, stale sign-off. Returns 1 if ``policies/`` is not here."""
    if not RUNBOOK.exists():
        print(f"no {RUNBOOK} under {Path.cwd()}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="clausewall-act1-") as name:
        tmp = Path(name)
        show_build(emit, tmp, gateway_pin, verbose)
        emit("")
        show_refusal(emit, tmp, verbose)
        emit("")
        show_stale(emit, tmp, verbose)
    return 0
