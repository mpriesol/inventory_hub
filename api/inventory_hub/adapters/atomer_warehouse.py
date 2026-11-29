"""The native invoicing warehouse, through the regular All4Net operator screens."""
from dataclasses import dataclass
from decimal import Decimal
import re
from time import monotonic
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import Error as BrowserError, sync_playwright

from inventory_hub.adapters.atomer_orders import guard_redirects
from inventory_hub.services.atomer_inventory_source import UNITS
from inventory_hub.services.item_units import ItemUnitError, validate_stock_quantity

ORIGIN = 'https://www.extranet.all4net.sk'
INDEX = ORIGIN + '/index.php'
KINDS = {'Príjemka': 'receipt', 'Výdajka': 'issue', 'Prevodka': 'transfer'}
TABLES = {'karty': 'SkladoveKartyZoznam', 'pohyby': 'pohybySkupinyZoznam'}
PAGE_SIZE = 100
MAX_PAGES = 100
ADD_DOCUMENT = 'Pridať skladový doklad (príjemka / výdajka)'


class WarehouseError(Exception):
    def __init__(self, reason, status=409):
        self.code, self.status = 'atomer_warehouse_' + reason, status
        super().__init__(self.code)


@dataclass(frozen=True)
class Card:
    id: int
    code: str
    name: str
    quantity: Decimal
    unit: str


@dataclass(frozen=True)
class Head:
    id: int
    kind: str
    date: str
    note: str
    lines: int


@dataclass(frozen=True)
class Movement:
    id: int
    code: str
    name: str
    warehouse: str
    quantity: Decimal
    unit: str


@dataclass(frozen=True)
class Document:
    head: Head
    reference: str
    movements: tuple[Movement, ...]


def normalized(value):
    return ' '.join(value.split())


def number(value):
    value = re.sub(r'\s+', '', value).replace('−', '-').replace(',', '.')
    if not re.fullmatch(r'-?[0-9]{1,9}(?:\.[0-9]{1,3})?', value):
        raise WarehouseError('unexpected_page')
    return Decimal(value)


def positive_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,18}', value) or int(value) > 9223372036854775807:
        raise WarehouseError('unexpected_page')
    return int(value)


def item_code(value):
    if not value or len(value) > 100 or not value.isprintable():
        raise WarehouseError('unexpected_page')
    return value


def parse_page(html, name, section):
    if len(html) > 12 * 1024 * 1024:
        raise WarehouseError('too_large')
    doc = BeautifulSoup(html, 'html.parser')
    title = f'Sklad:: {name}'
    wrap = doc.select_one(f'#div_zalozka_{section}')
    if (title not in {normalized(h.get_text(' ', strip=True)) for h in doc.select('h2')}
            or wrap is None or not wrap.select_one('select[name=range]')
            or not doc.select_one('a[href*="logout"]')):
        raise WarehouseError('wrong_warehouse')
    table = wrap.select_one(f'#{TABLES[section]}')
    if table is None:
        return []
    result = []
    for row in table.select('tbody > tr'):
        cells = [normalized(td.get_text(' ', strip=True)) for td in row.find_all('td', recursive=False)]
        if not cells:
            continue
        if section == 'karty':
            if len(cells) < 7 or row.get('id') != 'skladovaKarta' + cells[1].removesuffix('.'):
                raise WarehouseError('unexpected_page')
            result.append(Card(positive_id(cells[1].removesuffix('.')), item_code(cells[2]), cells[3],
                               number(cells[4]), UNITS.get(cells[5].casefold(), '')))
        else:
            if len(cells) < 7 or cells[2] not in KINDS:
                raise WarehouseError('unexpected_page')
            count = re.fullmatch(r'pohyby \(([0-9]{1,5})\)', cells[6])
            identifier = positive_id(cells[1].removesuffix('.'))
            if not count or not row.select_one(f'a[href="javascript:detailPohybySkupina({identifier})"]'):
                raise WarehouseError('unexpected_page')
            result.append(Head(identifier, KINDS[cells[2]], cells[3], cells[5], int(count[1])))
    if any(a.id <= b.id for a, b in zip(result, result[1:])):
        raise WarehouseError('incomplete')
    return result


def parse_document(html, expected):
    body = BeautifulSoup(html, 'html.parser')
    meta = {}
    for row in body.select('tr'):
        fields = row.find_all('td', recursive=False)
        if len(fields) == 2:
            key = normalized(fields[0].get_text(' ', strip=True))
            if key in ('ID dokladu:', 'Typ dokladu:', 'Identifikátor:', 'Poznámka:'):
                meta[key] = normalized(fields[1].get_text(' ', strip=True))
    if (meta.get('ID dokladu:') != str(expected.id) or KINDS.get(meta.get('Typ dokladu:')) != expected.kind
            or meta.get('Poznámka:', '') != expected.note or 'Identifikátor:' not in meta):
        raise WarehouseError('document_changed')
    moves = []
    for row in body.select('#SkladovePohyby tr[id^=kartaPohyb]'):
        cells = row.find_all('td', recursive=False)
        if len(cells) < 6:
            raise WarehouseError('unexpected_page')
        values = [normalized(cell.get_text(' ', strip=True)) for cell in cells[:6]]
        ident = positive_id(values[0])
        match = re.fullmatch(r'(.+?)\s+\[([^\[\]]+)\]', values[2])
        quantity = number(values[4])
        if not match or row.get('id') != f'kartaPohyb{ident}' or not quantity:
            raise WarehouseError('unexpected_page')
        if (expected.kind == 'issue' and quantity >= 0) or (expected.kind == 'receipt' and quantity <= 0):
            raise WarehouseError('unexpected_page')
        moves.append(Movement(ident, item_code(match[1]), values[3], match[2], quantity,
                              UNITS.get(values[5].casefold(), '')))
    # Details can contain lines in other warehouses. Never assume the selected
    # list filter also filtered the dialog's individual movements.
    if len(moves) != expected.lines or len({m.id for m in moves}) != len(moves):
        raise WarehouseError('incomplete')
    return Document(expected, meta['Identifikátor:'], tuple(moves))


def same_origin(url):
    parsed = urlsplit(url)
    return parsed.scheme == 'https' and parsed.netloc == 'www.extranet.all4net.sk' and '\\' not in url


def allowed_redirect(url, method, status, location):
    return (bool(location) and same_origin(urljoin(url, location)) and status in (301, 302, 303, 307, 308)
            and not (method == 'POST' and status in (307, 308)))


class Portal:
    def __init__(self, context, warehouse_id, name, access):
        self.id, self.name = warehouse_id, name
        self.until = monotonic() + 100
        self.login_target, self.write = None, False
        self.post_sent = False
        self.page = context.new_page()
        context.set_default_timeout(8000)
        context.route('**/*', self.route)
        self.redirect_guard = guard_redirects(context, self.page, allowed_redirect)
        self.page.goto(self.url('pohyby'), wait_until='domcontentloaded')
        password = self.page.locator('input[type=password]:visible')
        if password.count():
            self.login(password, access)
        self.read('pohyby')

    def route(self, route):
        request = route.request
        if not same_origin(request.url):
            route.abort()
        elif request.method == 'POST':
            if self.post_sent or not (request.url == self.login_target or self.write):
                route.abort()
            else:
                self.post_sent = True
                route.fallback()
        elif request.method not in ('GET', 'POST'):
            route.abort()
        else:
            route.fallback()

    def login(self, password, access):
        if password.count() != 1:
            raise WarehouseError('authentication_failed')
        form = password.locator('xpath=ancestor::form[1]')
        if form.count() != 1 or (form.get_attribute('method') or '').lower() != 'post':
            raise WarehouseError('authentication_failed')
        target = form.evaluate('(f) => f.action')
        user = form.locator('input:is([type=text],[type=email],:not([type])):visible')
        submit = form.locator('input[type=submit]:visible, button[type=submit]:visible')
        if (not same_origin(target) or urlsplit(target).path not in ('/', '/index.php')
                or user.count() != 1 or submit.count() != 1
                or form.locator('iframe[src*="captcha" i]:visible, [class*="captcha" i]:visible').count()):
            raise WarehouseError('authentication_failed')
        try:
            self.login_target = target
            self.post_sent = False
            user.fill(access.username)
            password.fill(access.password.get_secret_value())
            submit.click()
        finally:
            self.login_target = None
        if password.count():
            raise WarehouseError('authentication_failed')

    def url(self, section, page=1, note=None):
        query = dict(modul='sklad', sekcia=section, id_sklad=self.id, sort=8 if section == 'karty' else 4,
                     smer='desc', range=PAGE_SIZE, page=page)
        if section == 'karty':
            query.update(sklad=self.id, sklad_oznacenie='')
        if note is not None:
            query.update(polozkasearch='', filtrovat=1, typ_dokladu=2, poznamka=note)
        return INDEX + '?' + urlencode(query)

    def check_time(self):
        if monotonic() > self.until:
            raise WarehouseError('timeout')

    def read(self, section, page=1, note=None):
        self.check_time()
        target = self.url(section, page, note)
        response = self.page.goto(target, wait_until='domcontentloaded')
        actual = urlsplit(self.page.url)
        query = parse_qs(actual.query, keep_blank_values=True)
        expected = parse_qs(urlsplit(target).query, keep_blank_values=True)
        if (not response or not response.ok or not same_origin(self.page.url) or actual.path != '/index.php'
                or query != expected):
            raise WarehouseError('source_unavailable', 502)
        return parse_page(self.page.content(), self.name, section)

    def detail(self, head):
        self.check_time()
        self.page.locator(f'#pohybySkupinyZoznam a[href="javascript:detailPohybySkupina({head.id})"]').click()
        panel = self.page.locator('#pohybySkupinaNahlad')
        panel.locator('#SkladovePohyby').wait_for(state='visible')
        result = parse_document(panel.inner_html(), head)
        panel.get_by_role('link', name='Zavrieť', exact=True).click()
        panel.wait_for(state='hidden')
        return result

    def list_all(self, section, after=0, details=False, note=None):
        result, last = [], None
        for page in range(1, MAX_PAGES + 1):
            rows = self.read(section, page, note)
            if rows and last is not None and rows[0].id >= last:
                raise WarehouseError('incomplete')
            if rows:
                last = rows[-1].id
            subset = [row for row in rows if row.id > after]
            result.extend(self.detail(row) if details else row for row in subset)
            if len(rows) < PAGE_SIZE or len(subset) < len(rows):
                return result
        raise WarehouseError('too_large')

    def high_water(self):
        rows = self.read('pohyby')
        return rows[0].id if rows else 0

    def snapshot(self):
        checkpoint = self.high_water()
        cards = self.list_all('karty')
        if self.high_water() != checkpoint:
            raise WarehouseError('source_changed')
        return checkpoint, cards

    def changes(self, after):
        checkpoint = self.high_water()
        docs = self.list_all('pohyby', after=after, details=True)
        if self.high_water() != checkpoint or (checkpoint < after or docs and docs[0].head.id != checkpoint):
            raise WarehouseError('source_changed')
        return checkpoint, docs

    def find_receipt(self, marker):
        rows = self.read('pohyby', note=marker)
        exact = [row for row in rows if row.note == marker]
        if len(exact) > 1 or len(rows) >= PAGE_SIZE:
            raise WarehouseError('receipt_conflict')
        return self.detail(exact[0]) if exact else None

    def submit_receipt(self, marker, code, unit, quantity, unit_cost):
        self.read('pohyby')
        page = self.page
        page.locator('#div_zalozka_pohyby').get_by_role('link', name=ADD_DOCUMENT, exact=True).click()
        outer = page.locator('#add_pohyb_div')
        outer.locator('#sbPohybSkupinaTypNew').select_option(label='Príjemka')
        outer.locator('#tbPohybSkupinaIdentifikatorNew').fill(marker)
        outer.locator('#tbPohybSkupinaPoznamkaNew').fill(marker)
        page.locator('#div_zalozka_pohyby').get_by_role('link', name='Pridať položku', exact=True).click()
        fields = page.locator('#pohybySkupinaPohybFormNew')
        warehouse = fields.locator('#sbPohybSkladNew')
        warehouse.select_option(label=self.name)
        if warehouse.input_value() != str(self.id):
            raise WarehouseError('wrong_warehouse')
        search = fields.locator('#tbPohybSkladovaKartaAjaxNew')
        search.press_sequentially(code)
        items = fields.locator('#cbPohybSkladovaKartaNew')
        ending = re.compile(r'\| ' + re.escape(code) + r' \| ' + re.escape(self.name) + r' \| ([-\d,. ]+) (\S+)$')
        items.locator('option').filter(has_text=ending).first.wait_for(state='attached')
        options = [label for label in items.locator('option').all_text_contents() if ending.search(label.strip())]
        if len(options) != 1 or UNITS.get(ending.search(options[0].strip())[2].casefold()) != unit:
            raise WarehouseError('card_identity')
        items.select_option(label=options[0].strip())
        for key in ('Nakupna', 'Predajna'):
            if fields.locator(f'#tbPohyb{key}CenaZmenaNew').is_checked():
                raise WarehouseError('unexpected_page')
        currency = fields.locator('select option:checked').all_text_contents()
        if not any(normalized(label) == '(EUR) Euro' for label in currency):
            raise WarehouseError('currency')
        fields.locator('#sbPohybNakupnaCenaTypNew').select_option(label='bez DPH')
        fields.locator('#tbPohybNakupnaCenaNew').fill(format(unit_cost, 'f').replace('.', ','))
        fields.locator('#tbPohybMnozstvoNew').fill(format(quantity, 'f').replace('.', ','))
        self.write = True
        try:
            self.post_sent = False
            fields.locator('#btnAddPohybKarta').click()
            fields.wait_for(state='hidden')
            if not outer.is_visible() or code not in outer.inner_text():
                raise WarehouseError('draft_unverified')
            self.post_sent = False
            outer.locator('#btnAddPohybySkupina').click()
            outer.wait_for(state='hidden')
        finally:
            self.write = False
        self.page.wait_for_load_state('domcontentloaded')
        return self.find_receipt(marker)


def call(access, warehouse_id, name, operation):
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
            try:
                context = browser.new_context(accept_downloads=False, service_workers='block')
                return operation(Portal(context, warehouse_id, name, access))
            finally:
                browser.close()
    except BrowserError:
        raise WarehouseError('source_unavailable', 502) from None


def check_quantity(value, unit):
    try:
        validate_stock_quantity(value, unit)
    except ItemUnitError:
        raise WarehouseError('quantity') from None
