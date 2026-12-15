"""The two files the view reads (the audit log, the witness's statements): what changed in them."""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024  # the integrity check reads a whole file, up to this


class UnreadableError(Exception):
    """Why a file could not be read whole."""


@dataclass(frozen=True)
class FileId:
    device: int
    inode: int


@dataclass(frozen=True)
class Stat:
    file_id: FileId
    size: int
    mtime_ns: int
    ctime_ns: int  # unlike mtime, not settable by whoever rewrites the file


def stat_of(path: Path) -> Stat | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return Stat(FileId(st.st_dev, st.st_ino), st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def read_whole(path: Path) -> bytes:
    """The file's bytes; raises UnreadableError."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        raise UnreadableError(f"cannot read it: {exc.strerror}") from exc
    if len(data) > MAX_BYTES:
        raise UnreadableError("too large for the viewer")
    return data


@dataclass(frozen=True)
class Prefix:
    """The bytes of a file that were checked, remembered by their hash. Reading and hashing a file
    again is cheap; parsing its lines and verifying its signatures is not."""

    size: int = 0
    sha256: bytes = hashlib.sha256().digest()

    def starts(self, data: bytes) -> bool:
        return len(data) >= self.size and _sha256(data, self.size) == self.sha256

    @classmethod
    def of(cls, data: bytes, size: int) -> "Prefix":
        return cls(size, _sha256(data, size))


def _sha256(data: bytes, size: int) -> bytes:
    return hashlib.sha256(memoryview(data)[:size]).digest()
