"""One definition of purchase invoice coverage, independent of stored source roles."""
import asyncio
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import text

from inventory_hub.file_access import stored_document_path
from inventory_hub.settings import settings


def classify(has_pdf, parsed):
    if has_pdf:
        return 'withLines' if parsed else 'originalOnly'
    return 'linesOnly' if parsed else 'headerOnly'


def _readable(filename, path, expected_size):
    if not filename or not filename.lower().endswith('.pdf') or not path:
        return False
    try:
        file = stored_document_path(settings.INVENTORY_DATA_ROOT, path)
        if file.suffix.lower() != '.pdf' or expected_size and file.stat().st_size != expected_size:
            return False
        with file.open('rb') as stream:
            return stream.read(5) == b'%PDF-'
    except (HTTPException, OSError, ValueError):
        return False


def _project(rows, alternatives, with_lines):
    result = {}
    for row in rows:
        number = row['id']
        name = row['original_filename']
        missing = bool(name and name.lower().endswith('.pdf'))
        pdf = None
        if _readable(name, row['file_path'], row['file_size_bytes']):
            pdf = dict(kind='primary', filename=name, id=number)
        else:
            for file in alternatives[number]:
                if file['file_path'] == row['file_path']:
                    continue
                missing = True
                if _readable(file['filename'], file['file_path'], file['size_bytes']):
                    pdf = {k: file[k] for k in ('kind', 'id', 'filename')}
                    break
        parsed = number in with_lines
        result[number] = dict(evidence_state=classify(bool(pdf), parsed), invoice_pdf=pdf,
                              pdf_missing=missing and not pdf)
    return result


async def project(db, rows):
    """Check primary files, alternate invoice prints and explicitly assigned invoice PDFs.

    Do not infer a final invoice from an arbitrary PDF attachment or delivery note.
    Keep the primary file intact for replay, including CSV and ISDOC sources.
    """
    if not rows:
        return {}
    ids = [r['id'] for r in rows]
    # The editable header count alone is not proof of parsed positions.
    with_lines = set(await db.scalars(text("""
        SELECT DISTINCT invoice_id FROM uploaded_invoice_lines
        WHERE invoice_id=ANY(CAST(:ids AS bigint[]))
    """), {'ids': ids}))
    files = (await db.execute(text("""
        SELECT invoice_id, id, 'print' AS kind, filename, file_path, size_bytes
        FROM invoice_files WHERE invoice_id=ANY(CAST(:ids AS bigint[]))
        AND role='original' AND lower(filename) LIKE '%.pdf'
        UNION ALL
        SELECT invoice_id, id, 'related' AS kind, filename, file_path, NULL AS size_bytes
        FROM invoice_related_files WHERE invoice_id=ANY(CAST(:ids AS bigint[])) AND kind='pdf'
        ORDER BY invoice_id, kind, id
    """), {'ids': ids})).mappings()
    alternatives = defaultdict(list)
    for file in files:
        alternatives[file['invoice_id']].append(file)
    return await asyncio.to_thread(_project, rows, alternatives, with_lines)
