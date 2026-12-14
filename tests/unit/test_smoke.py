import importlib

import pytest

from clausewall import __version__
from clausewall.cli import main


@pytest.mark.parametrize("module", ["clausewall", "slopify", "agent", "cedarpy"])
def test_module_imports(module: str) -> None:
    importlib.import_module(module)


def test_cli_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"clausewall {__version__}"
