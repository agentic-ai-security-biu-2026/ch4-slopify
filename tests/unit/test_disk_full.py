"""A disk that fills up in the middle of a record, and has room again once the half is cut away:
nothing of the failed record may stay in the witness's store or the anchor file."""

import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from clausewall.gateway.anchor import Anchor, append_anchor
from clausewall.witness.store import StoreError, WitnessStore

from ..witness_lab import WITNESS_KEY
from .witness.test_protocol import chain, payload

HEAD = "0" * 64


class _FillsUp(io.FileIO):
    """Takes ten bytes, then is full once, then has room."""

    calls = 0

    def write(self, data: Any) -> int:
        self.calls += 1
        if self.calls == 2:
            raise OSError(28, "No space left on device")
        return super().write(bytes(data)[:10] if self.calls == 1 else data)


def _fill_up(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.open

    def opened(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if mode == "ab":
            return io.BufferedWriter(_FillsUp(str(path), mode))
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)


def _store(path: Path) -> Callable[[int], object]:
    store, log = WitnessStore(path, WITNESS_KEY), chain(3)
    return lambda count: store.accept("clausewall", payload(log[:count]))


def _anchors(path: Path) -> Callable[[int], object]:
    return lambda n: append_anchor(path, Anchor(n, HEAD, "2026-12-15T00:00:00Z", None), b"key")


@pytest.mark.parametrize("writer", [_store, _anchors])
def test_a_half_written_record_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: Callable[[Path], Callable[[int], Any]]
) -> None:
    path = tmp_path / "records"
    append = writer(path)
    append(1)
    before = path.read_bytes()
    with monkeypatch.context() as full:
        _fill_up(full)
        with pytest.raises((StoreError, OSError)):
            append(2)
    assert path.read_bytes() == before
