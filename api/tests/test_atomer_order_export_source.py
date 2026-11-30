import unittest

from bs4 import BeautifulSoup

from inventory_hub.adapters import atomer_orders as adapter


class TransportTest(unittest.TestCase):
    def test_foreign_redirect_and_credential_replay_blocked(self):
        for target in ("http://www.atomer.com/admin/", "https://unrelated.invalid/admin/",
                       "https://www.atomer.com@other.invalid/admin/index.php", "/admin/index.php?akcia=ina"):
            self.assertFalse(adapter.redirect_ok(adapter.LOGIN, "POST", 302, target))
        self.assertFalse(adapter.redirect_ok(adapter.LOGIN, "POST", 307, "/admin/index.php"))
        self.assertTrue(adapter.redirect_ok(adapter.LOGIN, "POST", 303, "/admin/index.php"))

    def test_xml_errors_never_become_successful_empty_exports(self):
        for document in (b"", b"<html><body>Log in</body></html>", b"<error><message/></error>",
                         b"<!DOCTYPE orders SYSTEM 'https://unrelated.invalid/orders'><orders/>",
                         b"<orders/>", b"<truncated"):
            with self.assertRaisesRegex(adapter.AtomerOrderSourceError, "invalid_export"):
                adapter.parse_order_xml(document)

    def test_duplicate_selected_identifiers_are_not_counted_as_distinct_orders(self):
        form = BeautifulSoup('<form><input name="chbOznacObjednavka19" type="checkbox">' * 2,
                             "html.parser")
        with self.assertRaisesRegex(adapter.AtomerOrderSourceError, "incomplete"):
            adapter.selected_rows(form)


class NativeExportTest(unittest.TestCase):
    """Exercise a native popup submit in Chromium on synthetic, intercepted pages."""

    @classmethod
    def setUpClass(cls):
        import os
        from pathlib import Path
        from shutil import which
        from playwright.sync_api import sync_playwright

        cls.playwright = sync_playwright().start()
        try:
            chromium = cls.playwright.chromium
            executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or str(chromium.executable_path)
            if not Path(executable).is_file():
                executable = which("google-chrome") or which("chromium") or which("chromium-browser")
            if not executable:
                raise RuntimeError("Chromium required for the native order export fixture")
            cls.browser = chromium.launch(headless=True, executable_path=executable)
        except Exception:
            cls.playwright.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def run_fixture(self, *, count=2, wrong_project=False, response_numbers=("6101", "6102"),
                    change_filter=False, immediate=False, paged=False, fraudulent=False, footer=False, paging=False,
                    xml_label="exportovať do XML..."):
        from datetime import date
        from urllib.parse import parse_qs, urlsplit

        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        requests_seen = []
        xml_submissions = []
        shop_title = "wrong.sk - Atomer - Content Management System" if wrong_project else adapter.PROJECT_TITLE
        signed = '<title>' + shop_title + '</title>'
        dates = '<form method="get" action="/admin/index.php">' + ''.join(
            f'<input name="{key}" value="{value}">' for key, value in (
                ("datum-od", ""), ("datum-do", ""), ("datum-od-zmena", "" if change_filter else "2026-01-08"),
                ("datum-do-zmena", "2026-01-10"))) + '</form>'
        bulk = """<form method="post" id="formularAkcii" target="_new" action="">
          <select name="cbAkcii"><option value="15">Zmena</option><option value="35">Exportovať do XML</option></select>
          <input type="hidden" name="hIdObjednavok"><button>Potvrdiť</button>
          </form><script>document.querySelector('#formularAkcii').onsubmit = (event) => {
            let ids = [...document.querySelectorAll('input[name^="chbOznacObjednavka"]:checked')].map(x => x.name.slice('chbOznacObjednavka'.length));
            document.querySelector('[name="hIdObjednavok"]').value = ids.join('|');
          }</script>"""
        bulk = bulk.replace("Exportovať do XML", xml_label)
        # Checkbox IDs and order numbers are entirely synthetic.
        if immediate:
            bulk += """<script>const form=document.querySelector('#formularAkcii');
            form.querySelector('button').style.display='none';
            form.querySelector('select').onchange=()=>form.requestSubmit();</script>"""
        if fraudulent:
            bulk = bulk.replace(xml_label, "Zmeniť objednávku podľa XML")
        def fixture(route):
            req = route.request
            path = urlsplit(req.url).path
            requests_seen.append((req.method, path))
            if req.method == "GET" and path == "/admin/":
                body = '<form action="" method="post"><input type="text" name="email">' \
                       '<input type="password" name="password"><input type="submit" name="btnAdminLogin" value="Prihlásiť"></form>'
            elif req.method == "POST" and "cbAkcii" in parse_qs(req.post_data or ""):
                self.assertTrue(req.is_navigation_request())
                self.assertEqual(parse_qs(req.post_data)["hIdObjednavok"], ["6101|6102"])
                self.assertEqual(parse_qs(req.post_data)["cbAkcii"], ["35"])
                xml_submissions.append(req.method)
                data = b"<ORDERS>" + b"".join(
                    b"<ORDER><ORDER_NUMBER>" + n.encode() + b"</ORDER_NUMBER><ITEMS><ITEM><ID>SYNTHETIC</ID>"
                    b"<COUNT>1</COUNT></ITEM></ITEMS></ORDER>" for n in response_numbers) + b"</ORDERS>"
                route.fulfill(status=200, headers={"Content-Disposition": 'attachment; filename="orders.xml"',
                    "Content-Type": "application/xml"}, body=data)
                return
            elif req.method == "POST":
                self.assertEqual(path, "/admin/")
                body = signed
            elif parse_qs(urlsplit(req.url).query).get("akcia"):
                body = signed + dates
                if count:
                    page_rows = (6101,) if paged else (6101, 6102)
                    body += f'<p>1 - 40 z {count}</p>' + ''.join(
                        f'<input type="checkbox" value="1" name="chbOznacObjednavka{number}">' for number in page_rows) + bulk
                    if paged:
                        body += """<select name="cbPocetNaStranu"><option>40</option><option value="all">všetky</option></select>
                            <script>document.querySelector('[name="cbPocetNaStranu"]').onchange = () => {
                              let row = document.createElement('input'); row.type='checkbox'; row.value='1';
                              row.name='chbOznacObjednavka6102'; document.body.append(row); };</script>"""
                else:
                    body += (f'<footer>{adapter.EMPTY}</footer><div aria-busy="true">Loading</div>' if footer else
                             f'<div id="admin-obsah"><div id="searchObjednavky"></div>'
                             f'<p class="hlaska modra">{adapter.EMPTY}</p></div>')
                    if paging:
                        body += '<form id="formOdosliPocetDown"></form>'
            else:
                body = signed + dates
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        context.route("**/*", fixture)
        result = adapter.collect(context, {"username": "test@example.invalid", "password": "fixture"},
                                 date(2026, 1, 8), date(2026, 1, 10))
        self.assertEqual(requests_seen.count(("POST", "/admin/")), 1)
        self.assertEqual(requests_seen.count(("POST", "/admin/index.php")), 1 if count else 0)
        self.assertEqual(xml_submissions, ["POST"] if count else [])
        return result

    def test_signed_in_window_and_native_popup_export_exact_selected_orders(self):
        for immediate, label in ((True, "exportovať do XML..."), (False, "Exportovať do XML"), (True, "exportovať do XML…")):
            with self.subTest(immediate=immediate, label=label):
                result = self.run_fixture(immediate=immediate, xml_label=label)
                self.assertEqual(result.order_count, 2)
                self.assertIn(b"<ORDER_NUMBER>6102</ORDER_NUMBER>", result.content)

    def test_native_page_size_requires_all_rows(self):
        self.assertEqual(self.run_fixture(paged=True).order_count, 2)
        with self.assertRaisesRegex(adapter.AtomerOrderSourceError, "incomplete"):
            self.run_fixture(count=3)

    def test_positive_verified_empty_needs_no_export(self):
        result = self.run_fixture(count=0)
        self.assertEqual((result.order_count, result.content), (0, None))

    def test_loading_list_and_footer_message_never_confirm_empty(self):
        for flags in ({"footer": True}, {"paging": True}):
            with self.subTest(flags=flags), self.assertRaisesRegex(adapter.AtomerOrderSourceError, "incomplete"):
                self.run_fixture(count=0, **flags)

    def test_wrong_shop_date_and_missing_or_duplicate_order_fail(self):
        for kwargs, failure in (({"wrong_project": True}, "wrong_shop"), ({"change_filter": True}, "incomplete"),
                                ({"fraudulent": True}, "xml_action_missing"),
                                ({"response_numbers": ("6101",)}, "incomplete"),
                                ({"response_numbers": ("6102", "6102")}, "incomplete")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(adapter.AtomerOrderSourceError, failure):
                self.run_fixture(**kwargs)
