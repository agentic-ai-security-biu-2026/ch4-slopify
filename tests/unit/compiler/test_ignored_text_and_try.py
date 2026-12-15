"""Prose no rule holds is warned about; `clausewall try` reads one sentence and writes nothing."""

from pathlib import Path

import pytest

from clausewall.cli import main
from clausewall.compiler.clauses import split_runbook

ROOT = Path(__file__).resolve().parents[3]
POLICIES = str(ROOT / "policies")
RULE = "- **P1** — No agent may deploy to production.\n"


def ignored(text: str) -> tuple[tuple[int, str], ...]:
    return split_runbook(text, "r.md").ignored


def test_prose_beside_the_rules_is_reported_with_its_line() -> None:
    assert ignored(f"## Rules\n\n{RULE}\nSkip this for hotfixes.\n") == (
        (5, "Skip this for hotfixes."),
    )


def test_a_paragraph_is_reported_once_and_headings_are_not() -> None:
    text = f"## Rules\n\nRead these\nwith care.\n\n### Part one\n\n{RULE}"
    assert [line for line, _ in ignored(text)] == [3]


def test_nothing_is_reported_outside_the_rules_section_or_in_a_comment() -> None:
    text = f"# Book\n\nIntro words.\n\n## Rules\n\n{RULE}\n<!-- a note -->\n\n## Notes\n\nOther.\n"
    assert ignored(text) == ()


def copied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str) -> None:
    policies = tmp_path / "policies"
    policies.mkdir()
    for source in (ROOT / "policies").iterdir():
        if source.is_file():
            (policies / source.name).write_bytes(source.read_bytes())
    runbook = policies / "slopify-runbook.md"
    runbook.write_text(f"{runbook.read_text(encoding='utf-8')}{extra}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)


def test_compile_and_signoff_show_print_the_warning(tmp_path, monkeypatch, capsys) -> None:
    copied(tmp_path, monkeypatch, "\nSkip this for hotfixes.\n")
    main(["compile"])
    compiled = capsys.readouterr().out
    assert "warning [ignored text] policies/slopify-runbook.md:" in compiled
    assert "Skip this for hotfixes." in compiled
    assert main(["signoff", "P1", "--show"]) == 0
    assert "Skip this for hotfixes." in capsys.readouterr().out


def test_a_refused_runbook_still_prints_the_warning(tmp_path, monkeypatch, capsys) -> None:
    copied(
        tmp_path, monkeypatch, "- **P9** — Big changes need approval.\n\nSkip this for hotfixes.\n"
    )
    assert main(["compile"]) == 1
    assert "Skip this for hotfixes." in capsys.readouterr().out


def files(root: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_try_prints_the_read_back_and_writes_nothing(tmp_path, monkeypatch, capsys) -> None:
    copied(tmp_path, monkeypatch, "")
    before = files(tmp_path)
    assert main(["try", "No agent may deploy to production."]) == 0
    out = capsys.readouterr().out
    assert "Where: production" in out
    assert "nothing was written or signed" in out.lower()
    assert files(tmp_path) == before


def test_try_prints_the_question_and_exits_1(tmp_path, monkeypatch, capsys) -> None:
    copied(tmp_path, monkeypatch, "")
    assert main(["try", "Agents may not write to !production."]) == 1
    out = capsys.readouterr().out
    assert "[symbol]" in out
    assert "Summary:" not in out


def test_try_accepts_another_policy_set_from_anywhere(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    guide = str(ROOT / "examples" / "guide-policies")
    assert main(["try", "No agent may delete customer records.", "--policies-dir", guide]) == 0
    capsys.readouterr()
    assert main(["try", "No agent may delete customer records.", "--policies-dir", POLICIES]) == 1


@pytest.mark.parametrize(
    "sentence", ["", "   ", "No agent may deploy.\n- **P2** — No agent may write.", "a\nb"]
)
def test_try_takes_exactly_one_sentence(sentence: str, capsys) -> None:
    assert main(["try", sentence, "--policies-dir", POLICIES]) == 1
    assert "one rule sentence" in capsys.readouterr().out


def test_try_without_a_policy_set_says_so(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["try", "No agent may deploy to production."]) == 1
    assert "NOT TRIED" in capsys.readouterr().out
