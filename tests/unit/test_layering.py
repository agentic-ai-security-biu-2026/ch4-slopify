"""Who may import whom inside ``clausewall``, read from the source with ``ast``.

Every import counts, wherever it stands (top level, inside a function, under TYPE_CHECKING), and
is followed through the modules it reaches: a forbidden package cannot come in by a detour.
"""

import ast
from graphlib import TopologicalSorter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "clausewall"


def _name(path: Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


MODULES = {_name(path): path for path in (ROOT / PACKAGE).rglob("*.py")}


def _base(module: str, node: ast.ImportFrom) -> str:
    """The absolute module an ``import from`` names, with a relative one resolved."""
    if not node.level:
        return node.module or ""
    is_package = MODULES[module].name == "__init__.py"
    parts = module.split(".")
    parts = parts[: len(parts) - node.level + is_package]
    return ".".join([*parts, *([node.module] if node.module else [])])


def _imports(module: str, source: str) -> frozenset[str]:
    """The ``clausewall`` modules ``source`` imports, as if it were the file of ``module``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = _base(module, node)
            submodules = {f"{base}.{alias.name}" for alias in node.names} & MODULES.keys()
            # a package named only to reach its submodules is not itself the dependency
            found |= submodules or {base}
    return frozenset(name for name in found if name in MODULES and name != module)


GRAPH = {name: _imports(name, path.read_text(encoding="utf-8")) for name, path in MODULES.items()}


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _reached(package: str) -> frozenset[str]:
    """Every module the modules of ``package`` import, directly or through others."""
    seen: set[str] = set()
    todo = [name for name in GRAPH if _within(name, package)]
    assert todo, f"no module in {package}"
    while todo:
        new = GRAPH[todo.pop()] - seen
        seen |= new
        todo += new
    return frozenset(seen)


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("clausewall.compiler", "clausewall.gateway"),
        ("clausewall.compiler", "clausewall.cases"),
        ("clausewall.gateway", "clausewall.compiler"),
        ("clausewall.auditcheck", "clausewall.compiler"),
        ("clausewall.auditcheck", "clausewall.gateway"),
        ("clausewall.signoff_text", "clausewall.compiler"),
        ("clausewall.signoff_text", "clausewall.gateway"),
        # no language model compiles or enforces anything
        ("clausewall.compiler", "clausewall.llm"),
        ("clausewall.gateway", "clausewall.llm"),
        ("clausewall.auditcheck", "clausewall.llm"),
    ],
)
def test_a_layer_never_reaches_a_forbidden_one(package: str, forbidden: str) -> None:
    reached = {m for m in _reached(package) if _within(m, forbidden)}
    assert not reached, f"{package} must not import {sorted(reached)}"


def _top_level(source: str) -> set[str]:
    """The first name of every absolute module ``source`` imports, wherever the import stands."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name.partition(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.add((node.module or "").partition(".")[0])
    return found


def test_the_product_imports_neither_the_demo_agent_nor_the_mock_backend() -> None:
    offenders = {
        name: sorted(found)
        for name, path in MODULES.items()
        if (found := _top_level(path.read_text(encoding="utf-8")) & {"agent", "slopify"})
    }
    assert not offenders
    assert _top_level("def late():\n    from agent.live import loop") == {"agent"}


def test_there_is_no_import_cycle() -> None:
    TopologicalSorter(GRAPH).prepare()  # raises CycleError, naming the modules of the cycle


@pytest.mark.parametrize(
    "source",
    [
        "import clausewall.gateway.engine",
        "from clausewall.gateway.engine import Outcome",
        "from clausewall.gateway import engine",
        "from ..gateway import engine",
        "def late():\n    from clausewall.gateway.engine import Outcome",
    ],
)
def test_every_form_of_import_is_seen(source: str) -> None:
    assert _imports("clausewall.compiler.build", source) == {"clausewall.gateway.engine"}
