"""Private, replaceable report using the application's session and CSRF boundary."""
import hashlib
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import SecretStr

from inventory_hub.file_access import document_path
from inventory_hub.routers import auth, unlinked_report
from inventory_hub.services import unlinked_report as report
from inventory_hub.settings import settings

PATH = "/reports/neprepojene"
CONTENT = (b'<!doctype html><html lang="sk"><head></head><body>'
           b'<script type="application/json" id="data">[{"s":"fixture"}]</script>\n'
           b'<script>render("_2026-01-01.csv")</script></body></html>')


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        @asynccontextmanager
        async def db():
            yield object()

        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(settings, "INVENTORY_DATA_ROOT", self.root))
        self.enterContext(patch.object(settings, "AI_CONTENT_ACCESS_TOKEN", SecretStr("synthetic-test-secret-for-report")))
        self.enterContext(patch.object(settings, "USE_POSTGRES", True))
        self.enterContext(patch.object(auth, "get_session_context", db))
        self.enterContext(patch.object(auth.auth, "session_user", AsyncMock(
            side_effect=lambda db, token: {"role": token} if token in {"operator", "admin"} else None)))
        self.enterContext(patch.object(report, "RENDERER", hashlib.sha256(b'render("_DATE.csv")').hexdigest()))
        app = FastAPI()
        auth.install(app)
        app.include_router(unlinked_report.router)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://hub.test"))

    async def upload(self, content=CONTENT, expected="empty", headers=None):
        return await self.client.post(PATH, headers={"X-Hub-Request": "1"} if headers is None else headers,
            files={"file": ("../../arbitrary.html", content, "text/html")}, data={"expected": expected})

    async def test_cookie_roles_and_fixed_private_location(self):
        self.assertEqual((await self.client.get(PATH)).status_code, 401)
        self.assertEqual((await self.upload()).status_code, 401)
        self.client.cookies.set(auth.auth.COOKIE, "operator")
        self.assertIsNone((await self.client.get(PATH)).json()["html"])
        self.assertEqual((await self.upload()).status_code, 403)
        self.client.cookies.set(auth.auth.COOKIE, "admin")
        self.assertEqual((await self.upload(headers={})).status_code, 403)
        self.assertEqual((await self.upload(headers={"X-Hub-Request": "1", "Origin": "https://other.test"})).status_code, 403)
        self.assertEqual(list(self.root.iterdir()), [])
        saved = await self.upload()
        self.assertEqual(saved.status_code, 200)
        self.client.cookies.set(auth.auth.COOKIE, "operator")
        result = await self.client.get(PATH)
        self.assertEqual(result.json()["html"].encode(), CONTENT)
        self.assertEqual(result.json()["revision"], hashlib.sha256(CONTENT).hexdigest())
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertIn("application/json", result.headers["content-type"])
        self.assertIn("sandbox", result.headers["content-security-policy"])
        with self.assertRaises(HTTPException):
            document_path(self.root, ".neprepojene.html")

    async def test_atomic_replacement_validation_and_replay(self):
        self.client.cookies.set(auth.auth.COOKIE, "admin")
        rev = (await self.upload()).json()["revision"]
        self.assertEqual((await self.upload()).json()["revision"], rev)
        for bad in (b"\xff", b"unrelated", CONTENT.replace(b"render", b"other"), CONTENT.replace(b'[{"s"', b'[!"s"')):
            self.assertEqual((await self.upload(bad, rev)).status_code, 422)
        with patch.object(report, "LIMIT", 10):
            self.assertEqual((await self.upload(CONTENT, rev)).status_code, 413)
        new = CONTENT.replace(b"01-01", b"01-02")
        with patch.object(report.os, "replace", side_effect=OSError):
            self.assertEqual((await self.upload(new, rev)).status_code, 503)
        self.assertEqual((await self.client.get(PATH)).json()["html"].encode(), CONTENT)
        self.assertEqual((await self.upload(new, rev)).status_code, 200)
        self.assertEqual((await self.upload(CONTENT, rev)).status_code, 409)
        self.assertEqual((await self.client.get(PATH)).json()["html"].encode(), new)

    async def test_no_symlinks(self):
        self.client.cookies.set(auth.auth.COOKIE, "admin")
        outside = self.root / "other"
        outside.write_bytes(CONTENT)
        (self.root / ".neprepojene.html").symlink_to(outside)
        self.assertEqual((await self.client.get(PATH)).status_code, 503)
        self.assertEqual((await self.upload()).status_code, 503)
        self.assertEqual(outside.read_bytes(), CONTENT)
