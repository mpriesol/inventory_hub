"""Review and apply the return file for one immutable stocktake batch."""
import json
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, ValidationError, model_validator
from sqlalchemy import text

from inventory_hub.services import fifo, stocktake_batches as batches, stocktake_link
from inventory_hub.services.stocktake_common import fail, one


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Answer(_Strict):
    find_no: StrictInt = Field(gt=0)
    version: StrictInt = Field(ge=0)
    sku: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None = None
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None

    @model_validator(mode='after')
    def one_outcome(self):
        if bool(self.sku) == bool(self.question) or '\x00' in (self.sku or self.question):
            raise ValueError('Provide a specific SKU or an open question')
        return self


class ReturnFile(_Strict):
    format: Literal['hub-stocktake-v1']
    stocktake_id: UUID
    batch_id: UUID
    number: StrictInt = Field(gt=0)
    items: list[dict] = Field(min_length=1, max_length=10)
    results: list[Answer] = Field(min_length=1, max_length=10)


class Preview(_Strict):
    file: dict


class Confirm(Preview):
    preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(strict=True)


async def _verify(db, identifier, raw):
    try:
        file = ReturnFile.model_validate(raw)
    except ValidationError:
        fail('batch_file', 422)
    if file.stocktake_id != identifier:
        fail('batch_file', 422)
    original = await batches.batch_file(db, identifier, file.batch_id)
    # Never trust imported quantities, dates, locations or other count evidence.
    expected = [(item['find_no'],item['version']) for item in original['items']]
    answers = {(a.find_no,a.version):a for a in file.results}
    if (file.number != original['number'] or fifo.digest(file.items) != fifo.digest(original['items'])
            or len(answers) != len(file.results) or set(answers) != set(expected)):
        fail('batch_file', 422)
    ordered = [answers[key].model_dump() for key in expected]
    return file, ordered, fifo.digest(ordered)


def _response(file, file_hash, items, *, applied=False, replayed=False):
    # Tied only to this batch, its actual answers and resolved identities. Other
    # scanners changing unrelated quantities must not invalidate the preview.
    digest = fifo.digest([str(file.stocktake_id),str(file.batch_id),file_hash,items])
    return dict(preview_hash=digest, number=file.number, items=items, applied=applied, replayed=replayed)


async def _record(db, identifier, file, file_hash, actor, head, changes, items):
    revision = head['revision']
    for line, item in changes:
        card = item['card']
        if card:
            await stocktake_link.apply_link(db, identifier, head, line, card)
        event = dict(action='link_find' if card else 'question_find', batch_id=str(file.batch_id),
                     find_no=item['find_no'], sku=item['sku'], question=item['question'],
                     product_id=card['product_id'] if card else None)
        revision += 1
        await db.execute(text("""INSERT INTO stocktake_events
            (stocktake_id,request_id,payload,actor,line_key,event_no,before_count,after_count)
            VALUES (:id,:rid,CAST(:payload AS jsonb),:actor,:key,:seq,:qty,:qty)"""),
            dict(id=identifier,rid=uuid4(),payload=json.dumps(event),actor=actor,key=line['line_key'],
                 seq=revision,qty=line['counted']))
    await db.execute(text("UPDATE stocktakes SET revision=:rev WHERE id=:id"),dict(id=identifier, rev=revision))
    await db.execute(text("""INSERT INTO stocktake_find_results
        (stocktake_id,batch_id,file_hash,items,created_by) VALUES (:id,:batch,:hash,CAST(:items AS jsonb),:actor)"""),
        dict(id=identifier,batch=file.batch_id,hash=file_hash,items=json.dumps(items),actor=actor))


async def process(db, identifier: UUID, body: Preview, actor: str):
    """Serialize with edits, section transfers, other returns and closing the count."""
    confirm = isinstance(body, Confirm)
    if confirm and not body.confirmed:
        fail('batch_file', 422)
    head = await one(db, """SELECT * FROM stocktakes WHERE id=:id """ +
                     ('FOR UPDATE' if confirm else 'FOR SHARE'), id=identifier)
    if not head:
        fail('missing', 404)
    file, answers, file_hash = await _verify(db, identifier, body.file)
    saved = await one(db, """SELECT file_hash,items FROM stocktake_find_results
        WHERE stocktake_id=:id AND batch_id=:batch""", id=identifier,batch=file.batch_id)
    if saved:
        if saved['file_hash'] != file_hash:
            fail('batch_returned')
        return _response(file,file_hash,saved['items'],applied=True,replayed=True)
    if head['closed_at']:
        fail('closed')
    items, changes = [], []
    assigned: dict[str, Decimal] = {}
    for original,answer in zip(file.items,answers,strict=True):
        line = await one(db, """SELECT * FROM stocktake_lines WHERE stocktake_id=:id AND find_no=:num""",
                         id=identifier,num=original['find_no'])
        item = {**original,**answer,'card':None}
        if (not line or line['resolved_key'] or line['version'] != original['version']
                or line['product_id'] is not None or not line['counted'] or line['expected_reference']):
            item.update(status='changed',sku=None,question=None)
        else:
            if answer['sku']:
                sku = answer['sku']
                additional = assigned.get(sku, Decimal(0))
                card = await stocktake_link.plan_link(db, identifier, head, line, sku, additional=additional)
                assigned[sku] = additional + line['counted']
                item.update(status='resolved',card=card)
            else:
                item['status'] = 'question'
            changes.append((line,item))
        items.append(item)
    result = _response(file,file_hash,items,applied=confirm)
    if confirm:
        if body.preview_hash != result['preview_hash']:
            fail('batch_changed')
        await _record(db,identifier,file,file_hash,actor,head,changes,items)
    return result
