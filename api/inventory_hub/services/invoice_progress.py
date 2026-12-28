"""Supplier invoice coverage. Reading evidence never imports or restores a document."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date, datetime
import json
from pathlib import Path
import re
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from inventory_hub.file_access import code_component, confined_path
from inventory_hub.services import invoice_archive as archive, invoice_completeness as lists, invoice_processing, invoice_evidence
from inventory_hub.services.invoice_archive import InvoiceArchiveError
from inventory_hub.services.invoice_issuers import issuer_key, VAVRYS_ISSUER_KEYS
from inventory_hub.settings import settings


class Name(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=150)
    code: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,50}$")
    aliases: list[str] = Field(default_factory=list, max_length=15)

    @field_validator("name", "aliases")
    @classmethod
    def plain_name(cls, value):
        for part in value if isinstance(value, list) else [value]:
            if (not issuer_key(part) or len(part) > 150 or not part.isprintable()
                    or any(v in part for v in ("@", "://", "?", "|", "="))):
                raise ValueError("Enter supplier names only")
        return value


class Roster(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["goods", "service"]
    names: list[Name] = Field(min_length=1, max_length=200)


class Statement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=300)
    revision: StrictInt = Field(ge=0)
    source: Literal["owner", "b2b", "email", "combined"]
    checklist: lists.ChecklistRequest


async def supplier_roster(db, configs):
    """Key by stable identity. Working names never create an invoice owner."""
    owners = {}
    for code, name in (await db.execute(text("SELECT code, name FROM suppliers"))):
        owners['goods:' + code] = dict(name=name, code=code, card="database", aliases=[], service=False)
    for cfg in configs:
        subject = 'goods:' + cfg.code
        db_name = owners.get(subject, {}).get("name")
        card = "error" if cfg.config_error else "active" if cfg.is_active else "inactive"
        owners[subject] = dict(name=cfg.name, code=cfg.code, card=card, service=False,
                               aliases=[db_name] if db_name and db_name != cfg.name else [])
    for key, name in await db.execute(text("""SELECT issuer_key, min(issuer_name) FROM uploaded_invoices
        WHERE direction='purchase' AND is_service_invoice GROUP BY issuer_key""")):
        owners['service:' + key] = dict(name=name, code=None, card="service", aliases=[], service=True)
    for item in (await db.execute(text("SELECT * FROM invoice_progress_names ORDER BY id"))).mappings():
        code, service = item["supplier_code"], item["kind"] == 'service'
        subject = ('service:' + item['name_key'] if service else
                   'goods:' + code if code else f"pending:{item['id']}")
        owner = owners.setdefault(subject, dict(name=item['name'], code=None, aliases=[],
                                               card='service' if service else 'pending', service=service))
        names = [*owner['aliases'], owner['name'], *item['aliases']]
        owner['name'] = item['name']
        owner['aliases'] = list(dict.fromkeys(n for n in names if n != owner['name']))
        if code:
            owner['previous'] = f"pending:{item['id']}"
    return owners


async def prepare_supplier(db, configs, code, name):
    """Under the creation lock, claim one exact working name or reject a collision.

    A broad normalized comparison can stop creation, but cannot merge identities.
    The caller commits the claim only after the config has been saved.
    """
    def conflict():
        raise HTTPException(409, detail={"code": "supplier_identity_conflict"})

    def exact(value):
        return " ".join(value.casefold().split())

    if not issuer_key(name) or not issuer_key(code) or len(code) > 50 or len(name) > 150:
        conflict()
    owners = await supplier_roster(db, configs)
    identity = {issuer_key(name), issuer_key(code)}
    match = None
    existing = owners.get("goods:" + code)
    for subject, owner in owners.items():
        if owner['service']:
            continue
        names = [owner['name'], *owner['aliases']]
        if subject == "goods:" + code:
            if owner['card'] != 'database' or exact(name) not in {exact(n) for n in names}:
                conflict()
            continue
        if not identity.intersection(issuer_key(v) for v in [*names, owner['code']] if v):
            continue
        if (match or not subject.startswith("pending:") or exact(name) != exact(owner['name'])
                or (existing and existing.get('previous'))):
            conflict()
        match = int(subject.split(':')[1])
    if match:
        claimed = await db.scalar(text("""UPDATE invoice_progress_names SET supplier_code=:code
            WHERE id=:id AND kind='goods' AND supplier_code IS NULL RETURNING id"""),
            dict(code=code, id=match))
        if not claimed:
            conflict()


async def add_names(db, configs, request, actor):
    owners = await supplier_roster(db, configs)
    pairs = set()
    for item in request.names:
        key = issuer_key(item.name) if request.kind == "service" else item.name.casefold()
        code = item.code
        if code and (request.kind == "service" or not owners.get('goods:' + code, {}).get("code")):
            raise InvoiceArchiveError("invoice_owner_missing", 422)
        if request.kind == "goods" and not code:
            matches = [o['code'] for o in owners.values() if o['code'] and
                       key in {v.casefold() for v in [o['name'], o['code'], *o['aliases']]}]
            if len(matches) > 1:
                raise InvoiceArchiveError("invoice_progress_conflict")
            code = next(iter(matches), None)
        if key in pairs:
            raise InvoiceArchiveError("invoice_progress_conflict")
        pairs.add(key)
        try:
            result = await db.execute(text("""
                INSERT INTO invoice_progress_names(kind,name_key,name,aliases,supplier_code,actor)
                VALUES (:kind,:key,:name,:aliases,:code,:actor)
                ON CONFLICT(kind,name_key) DO UPDATE SET
                    supplier_code=COALESCE(invoice_progress_names.supplier_code,excluded.supplier_code),
                    aliases=ARRAY(SELECT DISTINCT unnest(invoice_progress_names.aliases || excluded.aliases))
                WHERE invoice_progress_names.supplier_code IS NULL OR excluded.supplier_code IS NULL
                    OR invoice_progress_names.supplier_code=excluded.supplier_code
                RETURNING id
            """), dict(kind=request.kind, key=key, name=item.name, aliases=item.aliases, code=code, actor=actor))
        except IntegrityError:
            raise InvoiceArchiveError("invoice_progress_conflict") from None
        if not result.scalar():
            raise InvoiceArchiveError("invoice_progress_conflict")
    return {"count": len(pairs)}


def _scope(subject, owner):
    return [subject, owner["previous"]] if owner.get("previous") else [subject]


def _statement(owner, request, *, saving, b2b=False):
    code = owner["code"]
    valid = {issuer_key(v) for v in (owner["name"], code, *owner["aliases"]) if v}
    if code == 'vavrys':
        valid.update(VAVRYS_ISSUER_KEYS)
    entries, numbers = [], set()
    for row in request.rows:
        printed = issuer_key(row.issuer)
        issuer = (row.issuer if code == 'vavrys' and printed in VAVRYS_ISSUER_KEYS else code or owner["name"])
        key = issuer_key(issuer), lists.invoice_number_key(row.number)
        if printed not in valid:
            row = row.model_copy(update={"issue": "issuer"})
        if saving and (row.issue or not key[1] or key in numbers or not row.invoice_date or lists.header_issue(row)
                       or not request.date_from <= row.invoice_date <= request.date_to):
            raise InvoiceArchiveError("invoice_progress_rows", 422)
        numbers.add(key)
        # The operator chooses the source after comparison. Keep the preview
        # intact, but persist payment observations only for B2B statements.
        keep_payment = not saving or b2b
        entries.append(row.model_copy(update={"issuer": issuer, "raw": None,
            "settlement": row.settlement if keep_payment else None,
            "paid": row.paid if keep_payment else None, "outstanding": row.outstanding if keep_payment else None}))
    return request.model_copy(update={"supplier_code": code, "rows": entries})


async def _documents(db, subject=None):
    rows = (await db.execute(text("""
        SELECT s.code AS supplier_code, s.name AS supplier_name, u.id, u.invoice_number, u.invoice_date,
            u.document_type, u.is_parsed, u.items_count, u.original_filename, u.file_path, u.file_size_bytes, u.archived_at,
            u.issuer_key, u.issuer_name, u.is_service_invoice, u.source_key, u.source_data->'index_candidates' AS candidates,
            u.due_date,u.total_amount,u.total_with_vat,u.currency,u.vat_rate,u.vat_included
        FROM uploaded_invoices u LEFT JOIN suppliers s ON s.id=u.supplier_id
        WHERE u.direction='purchase' AND (CAST(:subject AS text) IS NULL OR
            CASE WHEN u.is_service_invoice THEN 'service:' || u.issuer_key ELSE 'goods:' || s.code END = :subject)
        ORDER BY u.invoice_date DESC NULLS LAST, u.id DESC
    """), {"subject": subject})).mappings()
    groups = defaultdict(list)
    for row in rows:
        key = 'service:' + row['issuer_key'] if row['is_service_invoice'] else 'goods:' + row['supplier_code']
        groups[key].append(row)
    return groups


async def _validate(db, configs, payload, saving):
    request = payload.checklist
    owner = (await supplier_roster(db, configs)).get(payload.subject)
    if not owner or request.supplier_code != owner['code']:
        raise InvoiceArchiveError("invoice_owner_missing", 422)
    year = request.date_to.year
    if (not 2000 <= year <= 2100 or request.date_from != date(year, 1, 1)
            or request.date_to > datetime.now(ZoneInfo("Europe/Bratislava")).date()):
        raise InvoiceArchiveError("invoice_progress_dates", 422)
    return owner, _statement(owner, request, saving=saving, b2b=payload.source == "b2b")


async def compare(db, configs, payload):
    _, statement = await _validate(db, configs, payload, False)
    return lists.compare_rows(statement, (await _documents(db, payload.subject))[payload.subject])


async def save_list(db, configs, payload, actor):
    await db.execute(text("SELECT pg_advisory_xact_lock(691432278)"))
    owner, request = await _validate(db, configs, payload, True)
    year = request.date_to.year
    entries = [row.model_dump(mode="json", exclude_none=True) for row in request.rows]
    latest = (await db.execute(text("""SELECT id, through, entries, source FROM invoice_progress_lists
        WHERE year=:year AND subject=ANY(CAST(:scope AS text[])) ORDER BY id DESC LIMIT 1"""),
        dict(year=year, scope=_scope(payload.subject, owner)))).mappings().first()
    if (latest and latest["entries"] == entries and latest["through"] == request.date_to
            and latest['source'] == payload.source):
        return {"revision": latest["id"]}
    if (latest["id"] if latest else 0) != payload.revision:
        raise InvoiceArchiveError("invoice_progress_conflict")
    revision = await db.scalar(text("""INSERT INTO invoice_progress_lists(subject,year,through,source,entries,actor)
        VALUES(:subject,:year,:through,:source,CAST(:entries AS jsonb),:actor) RETURNING id"""),
        dict(subject=payload.subject, year=year, through=request.date_to, source=payload.source,
             entries=json.dumps(entries), actor=actor))
    return {"revision": revision}


def _evidence(code, rows):
    """Compare exact historical identifiers, across years. Never infer a date from a filename."""
    if not code:
        return None
    root = Path(settings.INVENTORY_DATA_ROOT)
    try:
        folder = confined_path(root, f"suppliers/{code_component(code)}/invoices/csv")
        csv = {path.stem for path in folder.glob("*.csv") if not path.is_symlink() and path.is_file()}
        index = archive._index_entries(root, code)
        known = set()
        for row in rows:
            known.update(invoice_processing._keys({**row, "source_data": {"index_candidates": row["candidates"]}}))
        # A parsed file already covered by an index entry isn't another invoice.
        indexed = {Path(str(entry["csv_path"])).stem for _, entries in index for entry in entries if entry.get("csv_path")}
        pending = ({key for key, _ in index} | (csv - indexed)) - known
        safe = sorted(key for key in pending if re.fullmatch(r"[\w./ -]{1,100}", key))
        return dict(csv=len(csv), unlinked=len(pending), numbers=safe)
    except (HTTPException, OSError, ValueError, InvoiceArchiveError):
        return {"error": True}


def _summarize(year, owners, groups, checks, *, counts_only=False):
    items = []
    for subject, owner in owners.items():
        rows = groups[subject]
        code = owner['code']
        baseline = max((checks[s] for s in _scope(subject, owner) if s in checks),
                       key=lambda item: item['id'], default=None)
        if counts_only and not baseline:
            continue
        docs, check = [], None
        numbers = {row['invoice_number'] for row in rows if row['invoice_number']}
        for row in rows:
            issued = row["invoice_date"]
            if issued and issued.year != year:
                continue
            number = row['invoice_number']
            suffix = re.fullmatch(r"(.+)_\d{14}", number or "")
            docs.append(dict(id=row["id"], number=number, date=issued, credit=row["document_type"] == "credit_note",
                             archived=row['archived_at'] is not None, state=row.get('state'),
                             evidence_state=row.get('evidence_state'),
                             possible_copy=bool(suffix and suffix[1] in numbers)))
        if baseline:
            through = baseline["through"]
            statement = lists.ChecklistRequest(supplier_code=code, date_from=date(year, 1, 1),
                                               date_to=through, rows=baseline["entries"])
            comparison = lists.compare_rows(_statement(owner, statement, saving=False), rows)
            found = {row["invoice_id"] for row in comparison["found"]}
            extra = [doc["id"] for doc in docs if not doc["archived"] and doc["date"]
                     and doc["date"] <= through and doc["id"] not in found]
            check = dict(revision=baseline["id"], through=through, checked=baseline['checked'],
                         invoice_count=sum(r.document_type == "invoice" for r in statement.rows),
                         source=baseline['source'], expected=len(statement.rows), found=len(found), extra=extra,
                         missing=[row["number"] for row in comparison["missing"]],
                         review=[dict(number=row["number"], reason=row["issue"]) for row in comparison["review"]])
        items.append(dict(subject=subject, name=owner['name'], aliases=owner['aliases'], code=code,
                          card=owner['card'], service=owner['service'], documents=docs, check=check,
                          evidence=None if counts_only else _evidence(code, rows)))
    return {"year": year, "items": items}


async def _latest(db, year):
    return {item["subject"]: item for item in (await db.execute(text("""
        SELECT DISTINCT ON (subject) id,subject,through,entries,source,
            (created_at AT TIME ZONE 'Europe/Bratislava')::date AS checked
        FROM invoice_progress_lists WHERE year=:year ORDER BY subject,id DESC
    """), {"year": year})).mappings()}


async def coverage(db, owners, year):
    """Project the same reference comparison, without invoice numbers or file reads."""
    checks = await _latest(db, year)
    if not checks:
        return {}
    summary = await asyncio.to_thread(_summarize, year, owners, await _documents(db), checks, counts_only=True)
    results = {}
    for item in summary['items']:
        check = item['check']
        undated = sum(not doc['archived'] and not doc['date'] for doc in item['documents'])
        results[item['subject']] = dict(
            source=check['source'], through=check['through'], checked=check['checked'],
            invoice_count=check['invoice_count'],
            expected=check['expected'], found=check['found'], missing=len(check['missing']),
            review=len(check['review']), extra=len(check['extra']), undated=undated,
            complete=bool(check['expected'] and check['expected'] == check['found'] and not (
                check['missing'] or check['review'] or check['extra'] or undated)))
    return results


async def report(db, configs, year):
    owners = await supplier_roster(db, configs)
    groups = await _documents(db)
    rows = [r for group in groups.values() for r in group
            if not r['invoice_date'] or r['invoice_date'].year == year]
    files = await invoice_evidence.project(db, rows)
    for group in groups.values():
        for i, row in enumerate(group):
            f = files.get(row['id'])
            if f:
                state = 'available' if f['invoice_pdf'] else 'unavailable' if f['pdf_missing'] else 'header'
                group[i] = dict(row, state=state, evidence_state=f['evidence_state'])
    checks = await _latest(db, year)
    return await asyncio.to_thread(_summarize, year, owners, groups, checks)


async def b2b_balances(db, ids):
    """Project supplier statements onto unique active documents, independent of Hub settlements."""
    from inventory_hub.services import invoice_finance as finance

    if not ids:
        return {}
    # Do not let a later manual coverage list erase supplier observations.
    observations = (await db.execute(text("""
        SELECT l.subject,l.created_at,entry.value AS item
        FROM invoice_progress_lists l CROSS JOIN LATERAL jsonb_array_elements(l.entries) AS entry(value)
        WHERE l.source='b2b' AND (entry.value->>'paid' IS NOT NULL OR entry.value->>'outstanding' IS NOT NULL
              OR entry.value->>'settlement' IS NOT NULL)
          AND l.subject IN (SELECT CASE WHEN u.is_service_invoice THEN 'service:' || u.issuer_key
                        ELSE 'goods:' || s.code END
               FROM uploaded_invoices u LEFT JOIN suppliers s ON s.id=u.supplier_id
               WHERE u.id=ANY(CAST(:ids AS bigint[])))
        ORDER BY l.id DESC
    """), dict(ids=ids))).mappings().all()
    if not observations:
        return {}
    groups = await _documents(db)
    selected, result = set(ids), {}
    ledger = {r['id']: finance.snapshot(r) for r in await finance.financial_rows(
        db, conditions="ui.id=ANY(CAST(:ids AS bigint[]))", params={"ids": ids})}
    index = defaultdict(list)
    for subject, docs in groups.items():
        for doc in docs:
            if not doc['archived_at'] and doc['invoice_number']:
                index[subject, lists.invoice_number_key(doc['invoice_number']), doc['document_type']].append(doc)
    for observation in observations:
        item, subject = observation['item'], observation['subject']
        rows = index[subject, lists.invoice_number_key(item['number']), item['document_type']]
        if issuer_key(item['issuer']) in VAVRYS_ISSUER_KEYS:
            rows = [r for r in rows if r['issuer_key'] == issuer_key(item['issuer'])]
        if len(rows) != 1 or rows[0]['id'] not in selected:
            continue
        row = rows[0]
        identifier = row['id']
        if (identifier in result or not row['invoice_date'] or str(row['invoice_date']) != item['invoice_date']
                or not item.get('currency') or item.get('amount') is None or identifier not in ledger):
            continue
        total = finance.amount_value(item['amount'])
        if item['document_type'] == 'credit_note':
            total = -abs(total)
        if item.get('outstanding') is not None:
            remaining = finance.amount_value(item['outstanding'])
        elif item.get('paid') is not None:
            remaining = total - finance.amount_value(item['paid'])
        else:
            remaining = {'paid': 0, 'unpaid': total}.get(item.get('settlement'))
        status = item.get('settlement') or ('paid' if remaining == 0 else 'unpaid' if remaining == total else 'partial')
        state = ledger[identifier]
        mismatch = (state['currency'] != item['currency'] or state['gross_amount'] != finance.money(total)
                    or state['status'] != 'unknown' and (state['status'] != status or
                        remaining is not None and state['outstanding_amount'] != finance.money(remaining)))
        result[identifier] = dict(source='b2b', checked=observation['created_at'], currency=item['currency'],
            outstanding=finance.money(remaining), status=status,
            comparison='mismatch' if mismatch else 'unknown' if state['status'] == 'unknown' else 'match')
    return result
