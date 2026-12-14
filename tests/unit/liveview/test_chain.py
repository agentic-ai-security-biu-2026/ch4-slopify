"""The keyless chain check agrees with the gateway's keyed one on a real log, and catches edits."""

from clausewall.gateway.audit import scan_log
from clausewall.liveview.chain import check_chain

from .conftest import KEY, Night, play_black_friday


def _real_log(night: Night) -> bytes:
    play_black_friday(night)
    assert scan_log(night.audit_path, KEY).problems == ()  # the gateway's own check, with the key
    return night.audit_path.read_bytes()


def test_a_real_gateway_log_is_intact(night: Night) -> None:
    data = _real_log(night)
    report = check_chain(data)
    lines = data.count(b"\n")
    assert report.consistent and report.lines == lines > 20
    assert report.head_seq == lines - 1
    assert report.problem_line is None and not report.partial_tail


def test_a_deny_edited_to_allow_breaks_the_chain(night: Night) -> None:
    lines = _real_log(night).split(b"\n")
    n = next(i for i, line in enumerate(lines) if b'"decision":"deny"' in line)
    lines[n] = lines[n].replace(b'"decision":"deny"', b'"decision":"allow"')
    report = check_chain(b"\n".join(lines))
    assert not report.consistent
    assert report.problem_line == n + 1
    assert report.problem is not None and "edited" in report.problem


def test_a_deleted_line_breaks_the_chain(night: Night) -> None:
    lines = _real_log(night).split(b"\n")
    del lines[5]
    report = check_chain(b"\n".join(lines))
    assert (report.consistent, report.problem_line) == (False, 6)
    assert report.problem is not None and "seq" in report.problem


def test_a_reserialized_line_breaks_the_chain(night: Night) -> None:
    lines = _real_log(night).split(b"\n")
    lines[2] = lines[2].replace(b'":', b'": ', 1)
    assert check_chain(b"\n".join(lines)).problem_line == 3


def test_garbage_breaks_the_chain() -> None:
    assert check_chain(b"not json\n").problem == "not valid JSON"
    assert check_chain(b"[1]\n").problem == "not a JSON object"


def test_an_empty_log_is_intact_and_a_line_being_written_is_not_a_break(night: Night) -> None:
    empty = check_chain(b"")
    assert (empty.lines, empty.consistent, empty.head_seq) == (0, True, None)
    data = _real_log(night)
    report = check_chain(data + b'{"seq":')
    assert report.consistent and report.partial_tail


def test_the_viewer_never_needs_the_key() -> None:
    # check_chain takes bytes only: there is no key parameter to pass one through.
    assert check_chain.__code__.co_varnames[: check_chain.__code__.co_argcount] == ("data",)
