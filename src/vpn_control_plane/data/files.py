from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def encode_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: Path, content: bytes, *, mode: int = 0o600, replace: bool = True) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
        fsync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


class RevisionFiles:
    def __init__(self, directory: Path, current: Path | None = None) -> None:
        self.directory = directory
        self.current = current if current is not None else directory / "latest.json"
        self.history = directory / ".history"

    def path(self, revision: int) -> Path:
        return self.directory / f"{revision}.json"

    def metadata_path(self, revision: int) -> Path:
        return self.history / f"{revision}.json"

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.history.mkdir(mode=0o700, exist_ok=True)
        with os.fdopen(os.open(self.history / "lock", os.O_CREAT | os.O_RDWR, 0o600), "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def current_id(self) -> int | None:
        try:
            target = os.readlink(self.current)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.EINVAL:  # readlink on an ordinary bootstrap/import file
                return None
            raise
        name = os.path.basename(target)
        if not re.fullmatch(r"[1-9][0-9]*\.json", name):
            raise ValueError(f"invalid revision link at {self.current}")
        revision = int(name[:-5])
        path = self.path(revision)
        if target != os.path.relpath(path, self.current.parent) or path.is_symlink() or not path.is_file():
            raise ValueError(f"invalid revision link at {self.current}")
        return revision

    def activate(self, revision: int, *, replace: bool = True) -> None:
        target = os.path.relpath(self.path(revision), self.current.parent)
        if replace:
            # Writers share the directory lock, so a single temporary link can be reused after a crash.
            link = self.history / "next"
            link.unlink(missing_ok=True)
            os.symlink(target, link)
            os.replace(link, self.current)
        else:
            os.symlink(target, self.current)
        fsync_directory(self.current.parent)
