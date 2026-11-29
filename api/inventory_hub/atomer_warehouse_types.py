from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

CardCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class WarehousePreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: UUID
    remote_warehouse_id: int = Field(ge=1, le=9007199254740991, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    codes: list[CardCode] = Field(default_factory=list, max_length=2000)


class WarehouseToggle(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=1, strict=True)
    enabled: StrictBool
    confirmed: StrictBool = False
