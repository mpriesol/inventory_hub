"""One private offline report. Never expose a user-selected path or serve HTML directly."""
import base64
import fcntl
import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException

from inventory_hub.settings import settings

LIMIT = 12 * 1024 * 1024
# Reviewed offline renderer only. The CSV filename date changes with each snapshot.
RENDERER = "4a78776a22f553a6cc717015a7c55fa5c5ea337e7d7216e12f32a0cf37190515"
DATA = '<script type="application/json" id="data">'


def _snapshot(raw: bytes) -> dict:
    if len(raw) > LIMIT:
        raise HTTPException(413, "Report too large")
    try:
        html = raw.decode("utf-8")
        before, data = html.split(DATA)
        rows, tail = data.split("</script>", 1)
        script = tail.strip().removeprefix("<script>").removesuffix("</script></body></html>")
        normalized = re.sub(r"_\d{4}-\d{2}-\d{2}\.csv", "_DATE.csv", script)
        if (not before.startswith('<!doctype html><html lang="sk"><head>')
                or not tail.strip().startswith("<script>")
                or not tail.strip().endswith("</script></body></html>")
                or sha256(normalized.encode()).hexdigest() != RENDERER):
            raise ValueError
        items = json.loads(rows)
        if not isinstance(items, list) or not all(isinstance(row, dict) and row.get("s") for row in items):
            raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid report or unreviewed renderer") from None
    return {"html": html, "revision": sha256(raw).hexdigest(),
            "scriptHash": base64.b64encode(sha256(script.encode()).digest()).decode()}


def _target() -> Path:
    return settings.INVENTORY_DATA_ROOT / ".neprepojene.html"


def current() -> dict:
    try:
        with os.fdopen(os.open(_target(), os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            return _snapshot(stream.read(LIMIT + 1))
    except FileNotFoundError:
        return {"html": None, "revision": "empty", "scriptHash": None}
    except OSError:
        raise HTTPException(503, "Report unavailable") from None


def publish(raw: bytes, expected: str) -> dict:
    revision = _snapshot(raw)["revision"]
    target = _target()
    try:
        fd = os.open(target.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            previous = current()["revision"]
            if previous == revision:
                return {"revision": revision}
            if previous != expected:
                raise HTTPException(409, "Report has changed")
            with NamedTemporaryFile(dir=target.parent, prefix=".neprepojene-", delete_on_close=False) as tmp:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, target)
    except OSError:
        raise HTTPException(503, "Report storage unavailable") from None
    return {"revision": revision}
