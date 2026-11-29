from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator


def checked_text(value):
    if value is not None and not value.isprintable():
        raise ValueError('Expected printable text')
    return value


Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50,
                                        pattern='^[a-zA-Z0-9_-]+$')]


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    expected_revision: int = Field(ge=0, strict=True)
    warehouse_code: Code
    source_warehouse: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    brand: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    enabled: StrictBool

    _validate_text = field_validator('brand', 'source_warehouse')(checked_text)


class AdoptInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    preview_hash: str = Field(pattern='^[a-f0-9]{64}$')
    part: int = Field(ge=0, le=1000, strict=True)
    confirmed: StrictBool
