"""One shared preparation schedule. Step status and time are projections of its journal."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CATALOG = json.loads(Path(__file__).resolve().parents[1].joinpath("preparation_catalog.json").read_text("utf-8"))
_TASKS = {task["id"]: task for task in CATALOG}
_ROLES = {task["id"]: [step["role"] for step in task["steps"]] for task in CATALOG}


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=16)
    role: Literal["Z", "C", "P", "K"]
    action: Literal["assign", "start", "pause", "complete", "correct", "reopen"]
    seconds: int | None = Field(default=None, ge=0, le=2_147_483_647, strict=True)
    brief: str = Field(default="", max_length=8000, pattern=r"^[^\x00]*$")
    note: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    version: int = Field(ge=0, strict=True)
    changes: list[Change] = Field(min_length=1, max_length=33)


def _fail(code: str, status: int = 422):
    raise HTTPException(status, detail={"code": code})


def _prerequisites(task_id: str, role: str, done: bool):
    """H1.C denotes the technical milestone, H1 includes the staff check as well."""
    task = _TASKS[task_id]
    roles = _ROLES[task_id]
    index = roles.index(role)
    if index:
        yield (task_id, roles[index - 1])
    requirements = task["requires"]
    if done and role == roles[-1]:
        requirements = requirements + task.get("finish", [])
    for requirement in requirements:
        code, _, milestone = requirement.partition(".")
        yield (code, milestone or _ROLES[code][-1])


_TRANSITIONS = {
    "assign": ({None}, "assigned"),
    "start": ({None, "assigned", "paused"}, "running"),
    "pause": ({"running"}, "paused"),
    "complete": ({None, "assigned", "paused", "running"}, "done"),
    "correct": ({"assigned", "paused", "done"}, None),
    "reopen": ({"done"}, "paused"),
}


def _change(current: dict, change: Change, at: datetime) -> dict:
    key = (change.id, change.role)
    if change.role not in _ROLES.get(change.id, ()):
        _fail("unknown_step")
    if change.brief and (change.role, change.action) != ("Z", "complete"):
        _fail("invalid_transition")
    prior = current.get(key, {})
    allowed, target = _TRANSITIONS[change.action]
    if prior.get("state") not in allowed:
        _fail("invalid_transition")
    state = target or prior["state"]
    if change.action != "correct":
        for requirement in _prerequisites(*key, state == "done"):
            if current.get(requirement, {}).get("state") != "done":
                _fail("blocked")
    if change.action == "reopen":
        # A downstream step must first be paused or reopened, never silently undone.
        for other, event in current.items():
            if event["state"] in ("running", "done") and key in _prerequisites(*other, event["state"] == "done"):
                _fail("blocked")

    # The provided value replaces the total; omitted seconds stop the server
    # timer. An untimed completion with no supplied duration stays unknown.
    seconds = prior.get("seconds")
    if "seconds" in change.model_fields_set:
        if change.action not in ("complete", "pause", "correct"):
            _fail("invalid_transition")
        seconds = change.seconds
    elif change.action == "start" and seconds is None:
        seconds = 0
    elif prior.get("state") == "running":
        seconds += max(0, int((at - prior["at"]).total_seconds()))
    return {"id": change.id, "role": change.role, "action": change.action,
            "state": state, "seconds": seconds, "note": change.note.strip(),
            **({"brief": change.brief.strip()} if change.brief else {})}


def _batch(history: list[dict], changes: list[Change], at: datetime) -> list[dict]:
    current = {(event["id"], event["role"]): event for event in history}
    result = []
    for change in changes:
        event = _change(current, change, at)
        current[change.id, change.role] = {**event, "at": at}
        result.append(event)
        # Submitting a brief puts the corresponding Codey step in the queue.
        # Waiting for the actual start is not recorded as work.
        if (change.role == "Z" and change.action == "complete"
                and "C" in _ROLES[change.id] and (change.id, "C") not in current):
            assigned = _change(current, Change(id=change.id, role="C", action="assign"), at)
            current[change.id, "C"] = {**assigned, "at": at}
            result.append(assigned)
    return result


async def snapshot(db: AsyncSession) -> dict:
    rows = await db.execute(text("""
        SELECT version, request_id, actor, recorded_at, events
        FROM preparation_revisions ORDER BY version
    """))
    events = []
    version = 0
    for row in rows:
        version = row.version
        for event in row.events:
            events.append({**event, "at": row.recorded_at, "actor": row.actor, "request_id": row.request_id})
    return {"catalog": CATALOG, "version": version, "events": events,
            "server_time": await db.scalar(text("SELECT clock_timestamp()"))}


async def apply(db: AsyncSession, body: Command, actor: str) -> dict:
    # One plan, one lock including the initially empty journal. Another writer
    # must see the latest committed version before checking dependencies.
    await db.execute(text("SELECT pg_advisory_xact_lock(691432180)"))
    fingerprint = sha256(body.model_dump_json(exclude_unset=True).encode()).hexdigest()
    prior = (await db.execute(text("""
        SELECT actor, fingerprint FROM preparation_revisions WHERE request_id = :request_id
    """), {"request_id": body.request_id})).one_or_none()
    if prior:
        if prior.actor != actor or prior.fingerprint != fingerprint:
            _fail("reused_request", 409)
        return await snapshot(db)

    plan = await snapshot(db)
    if body.version != plan["version"]:
        _fail("stale_version", 409)
    at = plan["server_time"]
    batch = _batch(plan["events"], body.changes, at)
    version = body.version + 1
    await db.execute(text("""
        INSERT INTO preparation_revisions (version, request_id, fingerprint, actor, recorded_at, events)
        VALUES (:version, :request_id, :fingerprint, :actor, :at, CAST(:events AS jsonb))
    """), {"version": version, "request_id": body.request_id, "fingerprint": fingerprint,
           "actor": actor, "at": at, "events": json.dumps(batch, ensure_ascii=False)})
    plan["version"] = version
    for event in batch:
        plan["events"].append({**event, "at": at, "actor": actor, "request_id": body.request_id})
    return plan
