"""Operator-visible summaries for private Atomer order exports."""
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator


class ExportSettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: StrictInt = Field(ge=0)
    enabled: StrictBool


Window = Literal['today', 'since_checkpoint']
ManualTrigger = Literal['manual', 'before_import', 'after_import']


class OrderExportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    trigger: ManualTrigger = 'manual'
    window: Window | None = None
    receipt_run_id: UUID | None = None

    @model_validator(mode='after')
    def validate_receipt(self):
        if self.receipt_run_id is not None and self.trigger == 'manual':
            raise ValueError('Only before/after exports can be linked to a receipt run')
        if self.trigger != 'manual' and self.window == 'today':
            raise ValueError('Receipt exports use the checkpoint window')
        return self


Digest = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
ErrorCode = Annotated[str, Field(pattern=r'^[a-z0-9_]{1,120}$')]


class OrderExportRun(BaseModel):
    id: UUID
    status: Literal['queued', 'fetching', 'completed', 'failed']
    trigger: Literal['manual', 'daily', 'before_import', 'after_import']
    window: Window
    receipt_run_id: UUID | None
    date_from: date | None
    date_to: date | None
    timezone: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    order_count: int | None
    source_sha256: Digest | None
    download_available: bool
    expires_at: datetime | None
    error: ErrorCode | None


class ExportSettings(BaseModel):
    enabled: bool
    revision: int
    next_run_at: datetime | None
    checkpoint_at: datetime | None
    paused_reason: ErrorCode | None
    credentials_configured: bool
    latest_run: OrderExportRun | None


class RunHistory(BaseModel):
    items: list[OrderExportRun]


class CredentialStatus(BaseModel):
    configured: bool


class OrderItemEvidence(BaseModel):
    order_number: str
    state: str | None
    line_ref: int | None
    code: str | None
    ean: str | None
    quantity: str | None
    issues: list[Literal['order_state_invalid', 'items_invalid', 'code_invalid', 'ean_invalid',
                         'quantity_invalid', 'repeated_code']]


class OrderItemPage(BaseModel):
    run_id: UUID
    source_sha256: Digest | None
    source_total: int
    matched_total: int
    issue_count: int
    complete: bool
    offset: int
    limit: int
    items: list[OrderItemEvidence]


ComparisonKind = Literal['first_seen', 'not_observed_after', 'status_changed', 'item_added',
                         'item_removed', 'quantity_changed', 'unresolved']


class OrderComparisonRow(BaseModel):
    kind: ComparisonKind
    order_number: str
    code: str | None
    ean: str | None
    before_quantity: str | None
    after_quantity: str | None
    before_state: str | None
    after_state: str | None
    reason: Literal['state_invalid', 'items_invalid', 'identity_conflict'] | None


class OrderComparisonPage(BaseModel):
    after_run_id: UUID
    before_run_id: UUID
    receipt_run_id: UUID
    offset: int
    limit: int
    total: int
    counts: dict[ComparisonKind, int]
    items: list[OrderComparisonRow]
