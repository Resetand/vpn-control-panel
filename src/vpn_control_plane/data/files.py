from __future__ import annotations

import errno
import os
import re
from pathlib import Path


def fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class RevisionFiles:
    def __init__(self, directory: Path, current: Path | None = None) -> None:
        self.directory = directory
        self.current = current if current is not None else directory / "latest.json"
        self.history = directory / ".history"

    def path(self, revision: int) -> Path:
        return self.directory / f"{revision}.json"

    def metadata_path(self, revision: int) -> Path:
        return self.history / f"{revision}.json"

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
