"""Read quantities from the separate Atomer invoicing warehouse export."""
from collections import Counter
import csv
from decimal import Decimal, InvalidOperation
import io
import re
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from inventory_hub.services.item_units import ItemUnitError, validate_stock_quantity

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50000
REQUIRED = ('katalógové číslo', 'názov', 'sklad', 'počet', 'merná jednotka')
UNITS = {'ks': 'pcs', 'pár': 'pair', 'bal': 'pack', 'bal.': 'pack', 'm': 'm'}


class InventoryError(Exception):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def _text(value, length):
    if isinstance(value, str) and value.strip().isprintable() and len(value.strip()) <= length:
        return value.strip()
    return ''


def _catalogue_code(value, number_format):
    if type(value) in (int, float):
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number < 10**15:
            return ''
        if re.fullmatch('0{2,15}', number_format) and number == number.to_integral_value():
            return str(int(number)).zfill(len(number_format))
        if number_format not in ('General', '0') or number_format == '0' and number % 1:
            return ''
        return format(number.normalize(), 'f')
    return _text(value, 100)


def _quantity(value, unit):
    if isinstance(value, str) and not re.fullmatch(r'-?[0-9]{1,9}(?:[.,][0-9]{1,3})?', value.strip()):
        return None, 'quantity_invalid'
    if type(value) not in (str, int, float):
        return None, 'quantity_invalid'
    try:
        quantity = Decimal(str(value).strip().replace(',', '.'))
        if quantity.is_finite() and quantity < 0:
            return str(quantity), 'quantity_negative'
        validate_stock_quantity(quantity, unit)
    except (InvalidOperation, ItemUnitError):
        return None, 'quantity_invalid'
    return format(quantity.normalize(), 'f'), None


def _read_rows(rows, warehouse):
    header, _ = next(rows, ((), ()))
    header = [_text(cell, 100).casefold() for cell in header]
    if any(header.count(field) != 1 for field in REQUIRED):
        raise InventoryError('atomer_inventory_not_warehouse_export', 422)
    columns = [header.index(field) for field in REQUIRED]
    result, other_warehouses = [], 0
    for line, (row, formats) in enumerate(rows, 2):
        if line > MAX_ROWS + 1:
            raise InventoryError('atomer_inventory_source_too_large', 413)
        if not any(cell is not None and cell != '' for cell in row):
            continue
        if len(row) <= max(columns):
            raise InventoryError('atomer_inventory_not_warehouse_export', 422)
        raw_code, name, source, raw_qty, raw_unit = (row[i] for i in columns)
        if not _text(source, 255):
            raise InventoryError('atomer_inventory_not_warehouse_export', 422)
        if source.strip() != warehouse:
            other_warehouses += 1
            continue
        code = _catalogue_code(raw_code, formats[columns[0]] if formats else 'General')
        unit = UNITS.get(_text(raw_unit, 20).casefold())
        qty, issue = _quantity(raw_qty, unit) if unit else (None, 'unit_unsupported')
        result.append(dict(line=line, code=code, name=_text(name, 500), unit=unit, source_quantity=qty,
                           quantity='0' if issue == 'quantity_negative' else qty,
                           source_issue=(None if issue == 'quantity_negative' else issue) if code else 'code_invalid'))
    if not result:
        raise InventoryError('atomer_inventory_warehouse_missing', 422)
    duplicates = Counter(row['code'].casefold() for row in result if row['code'])
    for row in result:
        if duplicates[row['code'].casefold()] > 1:
            row['source_issue'] = 'code_duplicate'
    return result, other_warehouses


def parse(raw, warehouse):
    if not raw or len(raw) > MAX_BYTES:
        raise InventoryError('atomer_inventory_source_too_large', 413)
    try:
        if raw.startswith(b'PK\x03\x04'):
            with ZipFile(io.BytesIO(raw)) as archive:
                files = archive.infolist()
                if len(files) > 1000 or sum(f.file_size for f in files) > 80 * 1024 * 1024:
                    raise InventoryError('atomer_inventory_source_too_large', 413)
            workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
            try:
                if len(workbook.worksheets) != 1:
                    raise InventoryError('atomer_inventory_not_warehouse_export', 422)
                sheet = workbook.worksheets[0]
                sheet.reset_dimensions()
                cells = sheet.iter_rows(max_col=64)
                rows = (([None if c.data_type in ('f', 'e') else c.value for c in row],
                         [c.number_format for c in row]) for row in cells)
                return _read_rows(rows, warehouse)
            finally:
                workbook.close()
        try:
            content = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            content = raw.decode('cp1250')
        delimiter = csv.Sniffer().sniff(content.splitlines()[0], delimiters=';,\t').delimiter
        reader = csv.reader(io.StringIO(content, newline=''), delimiter=delimiter, strict=True)
        return _read_rows(((row, ()) for row in reader), warehouse)
    except (BadZipFile, InvalidFileException, ValueError, KeyError, IndexError, UnicodeError, csv.Error, SyntaxError):
        raise InventoryError('atomer_inventory_not_warehouse_export', 422) from None
