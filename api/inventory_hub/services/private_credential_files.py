"""Atomic, owner-only login files on the private credential mount."""
import json
import os
from pathlib import Path
import stat
import tempfile

from inventory_hub.settings import settings

MAX_BYTES = 8192


def _file(filename: str, *, create=False) -> Path:
    if not filename or Path(filename).name != filename or filename in ('.', '..'):
        raise ValueError('Invalid credential filename')
    root = settings.SUPPLIER_CREDENTIALS_ROOT
    public = settings.INVENTORY_DATA_ROOT.resolve()
    resolved = root.resolve()
    if (not root.is_absolute() or resolved == public or public in resolved.parents
            or resolved in public.parents or root.is_symlink()):
        raise ValueError("Private credential directory is unavailable")
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("Private credential directory is unavailable")
    # A fresh Docker named volume starts with 0755. Seal this owned private
    # directory before any credential read/write, without relying on SSH uid.
    if stat.S_IMODE(info.st_mode) != 0o700:
        root.chmod(0o700)
    return root / filename


def read(filename: str) -> bytes | None:
    try:
        fd = os.open(_file(filename), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > MAX_BYTES):
            raise ValueError("Invalid private credential file")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Invalid private credential file")
    return raw


def save_login(filename: str, username: str, password: str) -> None:
    temporary = None
    try:
        destination = _file(filename, create=True)
        root = destination.parent
        if destination.is_symlink():
            raise ValueError("Invalid private credential file")
        payload = json.dumps({"username": username, "password": password}, ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_BYTES:
            raise ValueError("Invalid private credential file")
        fd, temporary = tempfile.mkstemp(prefix=f".{filename}-", dir=root)
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        temporary = None
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
