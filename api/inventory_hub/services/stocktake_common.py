"""Common contracts for stocktake events, findings and count sections."""
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import text


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)]


class Command(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID


def fail(code, status=409):
    raise HTTPException(status, detail={'code': 'stocktake_' + code})


async def one(db, sql, **params):
    return (await db.execute(text(sql), params)).mappings().one_or_none()
