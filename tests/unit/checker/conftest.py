import pytest

from clausewall.catalog import load_catalog, load_inventory
from slopify.server import Store
from slopify.state import initial_state

from ...checker_lab import ROOT


@pytest.fixture
def store() -> Store:
    inventory = load_inventory(ROOT / "policies" / "inventory.yaml")
    return Store(load_catalog(ROOT / "policies" / "tools.yaml"), initial_state(inventory))
