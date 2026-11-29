"""Inputs for controlled issuance and an independent, opt-in shop cutover."""
import re
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator


OrderNumber = Annotated[str, Field(pattern=r'^[1-9][0-9]{0,19}$')]
Hash = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]


class BillingInput(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True, str_strip_whitespace=True)


class Issuer(BillingInput):
    name: StrictStr = Field(min_length=2, max_length=160)
    street: StrictStr = Field(min_length=2, max_length=160)
    city: StrictStr = Field(min_length=2, max_length=100)
    postal_code: StrictStr = Field(pattern=r'^\d{3} ?\d{2}$')
    company_id: StrictStr = Field(pattern=r'^\d{8}$')
    tax_id: StrictStr = Field(pattern=r'^\d{10}$')
    vat_id: StrictStr = Field(pattern=r'^SK\d{10}$')
    registry_entry: StrictStr = Field(min_length=2, max_length=220)
    iban: StrictStr | None = Field(default=None, pattern=r'^SK\d{22}$')

    @field_validator('name', 'street', 'city', 'registry_entry')
    @classmethod
    def printable(cls, value):
        if not value.isprintable():
            raise ValueError('Invalid billing text')
        return value

    @model_validator(mode='after')
    def valid_identifiers(self):
        if self.vat_id[2:] != self.tax_id:
            raise ValueError('VAT and tax IDs disagree')
        if self.iban and int(self.iban[4:] + '2820' + self.iban[2:4]) % 97 != 1:
            raise ValueError('Invalid IBAN checksum')
        return self


class BillingProfileInput(BillingInput):
    revision: StrictInt = Field(ge=0)
    issuer: Issuer
    series: StrictStr = Field(pattern=r'^[A-Z][A-Z0-9]{1,11}$')
    first_serial: StrictInt = Field(ge=1, le=999999)
    starts_on: date


class BillingSwitch(BillingInput):
    revision: StrictInt = Field(ge=1)
    enabled: StrictBool
    old_issuer_stopped: StrictBool = False


class InvoicePreview(BillingInput):
    order_number: OrderNumber
    delivered_on: date
    due_on: date


class InvoiceIssue(InvoicePreview):
    request_id: UUID
    preview_hash: Hash
    customer_type: Literal['consumer']
    delivered_and_advance_checked: Literal[True]


class CreditIssue(BillingInput):
    request_id: UUID
    reason: StrictStr = Field(min_length=3, max_length=250)
    confirmed: Literal[True]

    @field_validator('reason')
    @classmethod
    def printable(cls, value):
        if not value.isprintable() or re.search(r'[\r\n]', value):
            raise ValueError('Invalid reason')
        return value
