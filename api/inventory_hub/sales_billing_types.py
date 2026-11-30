"""Inputs for controlled issuance and an independent, opt-in shop cutover."""
import re
from datetime import date
from decimal import Decimal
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


class BuyerEdit(BillingInput):
    name: StrictStr = Field(min_length=2, max_length=160)
    street: StrictStr = Field(min_length=2, max_length=160)
    postal_city: StrictStr = Field(min_length=4, max_length=160)
    company_id: StrictStr | None = Field(default=None, pattern=r'^\d{8}$')
    tax_id: StrictStr | None = Field(default=None, pattern=r'^\d{10}$')
    vat_id: StrictStr | None = Field(default=None, pattern=r'^SK\d{10}$')

    @model_validator(mode='after')
    def readable(self):
        if not all(value.isprintable() for value in (self.name, self.street, self.postal_city)):
            raise ValueError('Invalid buyer address')
        return self


class LineEdit(BillingInput):
    position: StrictInt = Field(ge=1, le=260)
    description: StrictStr = Field(min_length=1, max_length=250)
    quantity: Decimal = Field(gt=0, max_digits=10, decimal_places=3)
    unit_net: Decimal = Field(ge=0, max_digits=12, decimal_places=4)
    rate: Literal[5, 19, 23]


class DraftEdit(BillingInput):
    reason: StrictStr = Field(min_length=3, max_length=250)
    buyer: BuyerEdit | None = None
    lines: list[LineEdit] = Field(default_factory=list, max_length=260)

    @model_validator(mode='after')
    def unique_changes(self):
        if (not self.buyer and not self.lines or len({r.position for r in self.lines}) != len(self.lines)
                or not self.reason.isprintable() or any(not r.description.isprintable() for r in self.lines)):
            raise ValueError('Invalid draft changes')
        return self


class Replacement(BillingInput):
    invoice_id: StrictInt = Field(gt=0)
    reason: StrictStr = Field(min_length=3, max_length=250, pattern=r"^[^\r\n]+$")


class InvoicePreview(BillingInput):
    replacement: Replacement | None = None
    order_number: OrderNumber
    delivered_on: date
    due_on: date
    edits: DraftEdit | None = None


class InvoiceIssue(InvoicePreview):
    link_to_order: StrictBool = False
    request_id: UUID
    preview_hash: Hash
    customer_type: Literal['consumer', 'business']
    delivered_and_advance_checked: Literal[True]


class CreditLine(BillingInput):
    position: StrictInt = Field(ge=1, le=260)
    quantity: Decimal = Field(gt=0, max_digits=10, decimal_places=3)


class CreditIssue(BillingInput):
    link_to_order: StrictBool = False
    lines: list[CreditLine] | None = Field(default=None, min_length=1, max_length=260)

    request_id: UUID
    reason: StrictStr = Field(min_length=3, max_length=250)
    confirmed: Literal[True]

    @field_validator('reason')
    @classmethod
    def printable(cls, value):
        if not value.isprintable() or re.search(r'[\r\n]', value):
            raise ValueError('Invalid reason')
        return value
