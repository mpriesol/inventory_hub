"""Exercise the operator form and marker readback in Chromium with synthetic pages."""
from decimal import Decimal
from html import escape
import unittest
from urllib.parse import parse_qs, urlsplit

import test_atomer_order_export_source as browser_fixture
from inventory_hub.adapters import atomer_warehouse as adapter
from inventory_hub.services.atomer_order_credentials import AtomerOrderCredentials

NAME, CODE = 'Fixture warehouse', 'T-17'
MARKER = 'HUB-STOCK-fixture'

FORM = """<div id="add_pohyb_div" hidden>
<form method="post">
<select id="sbPohybSkupinaTypNew" name="sbPohybSkupinaTyp">
  <option value="1">Výdajka</option><option value="2">Príjemka</option>
</select>
<input id="tbPohybSkupinaIdentifikatorNew" name="tbPohybSkupinaIdentifikator">
<textarea id="tbPohybSkupinaPoznamkaNew" name="tbPohybSkupinaPoznamka"></textarea>
<input name="code" type="hidden"><input name="quantity" type="hidden"><input name="cost" type="hidden">
<div id="staged"></div>
<a href="javascript:;" onclick="rowDialog.hidden=false">Pridať položku</a>
<input type="submit" id="btnAddPohybySkupina" name="btnAddPohybySkupina" value="Pridať doklad">
</form></div>
<div id="rowDialog" hidden><form id="pohybySkupinaPohybFormNew" onsubmit="stage(event)">
<select id="sbPohybSkladNew"><option value="41">Fixture warehouse</option></select>
<input id="tbPohybSkladovaKartaAjaxNew" oninput="findCard(this.value)">
<select id="cbPohybSkladovaKartaNew" multiple></select>
<select disabled><option selected>(EUR) Euro</option></select>
<input id="tbPohybNakupnaCenaZmenaNew" type="checkbox">
<input id="tbPohybPredajnaCenaZmenaNew" type="checkbox">
<select id="sbPohybNakupnaCenaTypNew"><option>bez DPH</option></select>
<input id="tbPohybNakupnaCenaNew"><input id="tbPohybMnozstvoNew">
<input id="btnAddPohybKarta" type="submit" value="Pridať">
</form></div>
<script>
function findCard(code) {
  const picker = document.querySelector('#cbPohybSkladovaKartaNew');
  picker.replaceChildren();
  if (code === 'T-17') picker.add(new Option('Fixture variant | T-17 | Fixture warehouse | 5 ks','71'));
}
function stage(event) {
  event.preventDefault();
  const outer = document.querySelector('#add_pohyb_div form');
  outer.elements.namedItem('code').value = 'T-17';
  outer.elements.namedItem('quantity').value = document.querySelector('#tbPohybMnozstvoNew').value;
  outer.elements.namedItem('cost').value = document.querySelector('#tbPohybNakupnaCenaNew').value;
  document.querySelector('#staged').textContent = 'T-17';
  document.querySelector('#rowDialog').hidden = true;
}
</script>"""


def document_view(post):
    note = escape(post['tbPohybSkupinaPoznamka'][0])
    amount = escape(post['quantity'][0])
    return (f'<table id="pohybySkupinyZoznam"><tbody><tr><td></td><td>100.</td><td>Príjemka</td>'
            f'<td>29.11.2026 19:15</td><td></td><td>{note}</td>'
            '<td><a href="javascript:detailPohybySkupina(100)">pohyby (1)</a></td></tr></tbody></table>'
            '<div id="pohybySkupinaNahlad" hidden><a href="javascript:;"'
            ' onclick="this.parentElement.hidden=true">Zavrieť</a>'
            f'<table><tbody><tr><td>ID dokladu:</td><td>100</td></tr><tr><td>Typ dokladu:</td><td>Príjemka</td></tr>'
            f'<tr><td>Identifikátor:</td><td>{note}</td></tr><tr><td>Poznámka:</td><td>{note}</td></tr></tbody></table>'
            f'<table id="SkladovePohyby"><tbody><tr id="kartaPohyb70"><td>70</td><td>29.11.2026 19:15</td>'
            f'<td>{CODE}<br>[{NAME}]</td><td>Fixture variant</td><td>{amount}</td><td>ks</td></tr></tbody></table></div>'
            '<script>function detailPohybySkupina(id) { document.querySelector("#pohybySkupinaNahlad").hidden=false; }</script>')


class WarehouseBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        browser_fixture.NativeExportTest.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        browser_fixture.NativeExportTest.tearDownClass.__func__(cls)

    def test_verified_receipt_uses_native_form_and_exact_readback(self):
        context = self.browser.new_context(service_workers='block')
        self.addCleanup(context.close)
        posts = []
        logged = False

        def fixture_route(route):
            nonlocal logged
            request = route.request
            self.assertTrue(adapter.same_origin(request.url))
            if request.method == 'POST':
                data = parse_qs(request.post_data or '')
                if 'password' in data:
                    self.assertEqual(data, {'username': ['fixture-user'], 'password': ['fixture-secret']})
                    logged = True
                else:
                    posts.append(data)
            if not logged:
                body = ('<form action="/index.php" method="post"><input type="text" name="username">'
                        '<input type="password" name="password"><button type="submit">Prihlásiť</button></form>')
            else:
                query = parse_qs(urlsplit(request.url).query)
                doc = document_view(posts[-1]) if posts and query.get('poznamka', [MARKER]) == [MARKER] else ''
                button = f'<a href="javascript:;" onclick="add_pohyb_div.hidden=false">{escape(adapter.ADD_DOCUMENT)}</a>'
                body = ('<a href="/index.php?logout">Odhlásiť</a><h2>Sklad:: Fixture warehouse</h2>'
                        f'<div id="div_zalozka_pohyby">{button}<select name="range"><option>100</option></select>'
                        f'{doc}{FORM}</div>')
            route.fulfill(status=200, content_type='text/html; charset=UTF-8', body=body)

        context.route('**/*', fixture_route)
        driver = adapter.Portal(context, 41, NAME, AtomerOrderCredentials(username='fixture-user', password='fixture-secret'))
        self.assertIsNone(driver.find_receipt(MARKER))
        receipt = driver.submit_receipt(MARKER, CODE, 'pcs', Decimal(2), Decimal('13.25'))
        self.assertEqual((receipt.head.id, receipt.reference, receipt.movements[0].quantity), (100, MARKER, Decimal(2)))
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]['sbPohybSkupinaTyp'], ['2'])
        self.assertEqual(posts[0]['cost'], ['13,25'])
        self.assertEqual(driver.find_receipt(MARKER), receipt)
        self.assertEqual(len(posts), 1)
