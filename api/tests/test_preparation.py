"""Schedule transitions and persistence are independent of stock movements."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
import httpx
from pydantic import SecretStr, ValidationError
from sqlalchemy import text

import test_catalog_db as fixture
from inventory_hub.database import get_session
from inventory_hub.routers import auth, preparation
from inventory_hub.services import preparation as service
from inventory_hub.settings import settings


def change(code, action="complete", **kwargs):
    task, role = code.split(".")
    return service.Change(id=task, role=role, action=action, **kwargs)


class PreparationTransitions(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.at = datetime(2026, 12, 17, tzinfo=timezone.utc)

    def send(self, *changes, seconds_later=0):
        self.at += timedelta(seconds=seconds_later)
        result = service._batch(self.events, changes, self.at)
        self.events.extend({**event, "at": self.at} for event in result)
        return result

    def test_assignment_timer_pause_resume_and_correction(self):
        self.send(change("H1.Z", "start"))
        assigned = self.send(change("H1.Z", brief="H1 - upravené zadanie"), seconds_later=85)
        self.assertEqual(assigned[0]["brief"], "H1 - upravené zadanie")
        self.assertEqual([(e["state"], e["seconds"]) for e in assigned], [("done", 85), ("assigned", None)])
        self.send(change("H1.C", "start"), seconds_later=100)
        self.send(change("H1.C", "pause"), seconds_later=40)
        self.send(change("H1.C", "start"), seconds_later=200)
        done = self.send(change("H1.C"), seconds_later=27)
        self.assertEqual(done[0]["seconds"], 67)
        check = self.send(change("H1.K"))
        self.assertIsNone(check[0]["seconds"])
        edit = self.send(change("H1.C", "correct", seconds=0, note="Time recorded on H2"))
        self.assertEqual((edit[0]["state"], edit[0]["seconds"]), ("done", 0))
        self.assertEqual(self.events[-3]["seconds"], 67)
        with self.assertRaises(HTTPException):
            self.send(change("H1.C", "reopen"))
        self.send(change("H1.K", "reopen"), change("H1.C", "reopen"))
        with self.assertRaises(HTTPException):
            self.send(change("H1.K"))

    def test_technical_dependencies_do_not_require_final_check(self):
        self.send(change("H1.Z", seconds=900), change("H2.Z", seconds=0))
        self.send(change("H1.C"))
        with self.assertRaises(HTTPException):
            self.send(change("H3.Z"))
        self.send(change("H2.C"), change("H3.Z"), change("H3.C", "start"))
        with self.assertRaises(HTTPException):
            self.send(change("H1.C", "reopen"))
        with self.assertRaises(HTTPException):
            self.send(change("T1.C"))

    def test_findings_can_start_early_but_wait_for_both_sections_to_finish(self):
        for task in service.CATALOG:
            for step in task["steps"]:
                self.send(change(task["id"] + "." + step["role"]))
            if task["id"] == "I1":
                break
        self.send(change("I4.Z"), change("I4.C"), change("I4.K", "start"), change("I2.P"))
        with self.assertRaises(HTTPException) as blocked:
            self.send(change("I4.K"))
        self.assertEqual(blocked.exception.detail["code"], "blocked")
        self.send(change("I3.P"), change("I4.K"))
        self.send(change("I5.C"))

    def test_reject_invalid_actions_durations_and_untrusted_fields(self):
        for item in (change("H1.C"), change("H1.Z", "pause"), change("H1.Z", "start", seconds=1),
                     change("P1.Z"), change("H99.C"), change("P1.P", brief="unexpected")):
            with self.assertRaises(HTTPException):
                self.send(item)
        for kwargs in ({"seconds": -1}, {"seconds": 1.5}, {"actor": "impostor"}, {"at": "2021-01-01"},
                       {"note": "nul\0"}, {"note": "x" * 2001}):
            with self.assertRaises(ValidationError):
                change("P1.P", **kwargs)


@unittest.skipUnless(fixture.TEST_URL, "Requires isolated localhost *_catalog_test")
class PreparationDatabaseTests(unittest.IsolatedAsyncioTestCase):
    write_feed = fixture.CatalogDatabaseTests.write_feed
    asyncTearDown = fixture.CatalogDatabaseTests.asyncTearDown

    async def asyncSetUp(self):
        await fixture.CatalogDatabaseTests.asyncSetUp(self)
        self.sql = (Path(__file__).resolve().parents[2] / "infra/db-init/080_preparation.sql").read_text()
        async with self.engine.begin() as conn:
            await conn.execute(text(self.sql))

    async def post(self, cmd, actor="user:12"):
        async with self.sessions.begin() as db:
            return await service.apply(db, cmd, actor)

    async def test_parallel_replay_stale_writes_and_retry_after_reload(self):
        cmd = service.Command(request_id=uuid4(), version=0,
                              changes=[change("H1.Z", seconds=900), change("H2.Z", seconds=0)])
        first, retry = await asyncio.gather(self.post(cmd), self.post(cmd))
        self.assertEqual(first["events"], retry["events"])
        self.assertEqual((first["version"], len(first["events"])), (1, 4))
        for actor, changes in (("user:12", [change("H4.Z")]), ("user:13", cmd.changes)):
            with self.assertRaises(HTTPException) as conflict:
                await self.post(cmd.model_copy(update={"changes": changes}), actor)
            self.assertEqual(conflict.exception.detail["code"], "reused_request")
        writers = [service.Command(request_id=uuid4(), version=1, changes=[change(code, "start")])
                   for code in ("H1.C", "H2.C")]
        responses = await asyncio.gather(*(self.post(writer) for writer in writers), return_exceptions=True)
        self.assertEqual([r.detail["code"] for r in responses if isinstance(r, HTTPException)], ["stale_version"])
        refreshed = await self.post(cmd)
        self.assertEqual((refreshed["version"], len(refreshed["events"])), (2, 5))
        self.assertLessEqual(refreshed["events"][-1]["at"], refreshed["server_time"])
        self.assertEqual(refreshed["events"][-1]["state"], "running")

    async def test_atomic_batch_rollback_and_repeatable_migration(self):
        cmd = service.Command(request_id=uuid4(), version=0, changes=[change("P1.P"), change("H3.Z")])
        with self.assertRaises(HTTPException):
            await self.post(cmd)
        async with self.sessions() as db:
            self.assertEqual((await service.snapshot(db))["events"], [])
        await self.post(service.Command(request_id=uuid4(), version=0, changes=[change("P1.P")]))
        async with self.sessions.begin() as db:
            await db.execute(text(self.sql))
            self.assertEqual((await service.snapshot(db))["version"], 1)
            self.assertEqual(await db.scalar(text("SELECT count(*) FROM stock_movements")), 0)

    async def test_http_private_shared_data_and_trusted_identity(self):
        async def session():
            async with self.sessions.begin() as db:
                yield db

        app = FastAPI()
        auth.install(app)
        app.include_router(preparation.router)
        app.dependency_overrides[get_session] = session
        token = "synthetic-operator-token-for-tests"
        payload = {"version": 0, "request_id": str(uuid4()), "changes": [
            {"id": "P1", "role": "P", "action": "complete", "seconds": 75}]}
        with patch.object(settings, "AI_CONTENT_ACCESS_TOKEN", SecretStr(token)), \
                patch.object(settings, "USE_POSTGRES", True), \
                patch.object(auth, "get_session_context", self.sessions.begin), \
                patch.object(auth.auth, "session_user", return_value={"id": 17, "role": "operator"}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://hub.test") as client:
                self.assertEqual((await client.get("/priprava")).status_code, 401)
                self.assertEqual((await client.post("/priprava/events", json=payload)).status_code, 401)
                client.cookies.set(auth.auth.COOKIE, "synthetic-test-session")
                self.assertEqual((await client.post("/priprava/events", json=payload)).status_code, 403)
                client.headers.update({"X-Hub-Request": "1", "Origin": "https://hub.test"})
                result = await client.post("/priprava/events", json=payload)
                self.assertEqual(result.status_code, 200, result.text[:120])
                self.assertEqual(result.json()["events"][0]["actor"], "user:17")
                client.cookies.clear()
                response = await client.get("/priprava", headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.json()["events"], result.json()["events"])
                self.assertEqual(len(response.json()["catalog"]), len(service.CATALOG))
