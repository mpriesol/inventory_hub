"""A native editor round-trip against an isolated xTrek-shaped fixture; no external connection."""

from urllib.parse import parse_qs
import unittest
from inventory_hub.adapters import atomer_delivery as writer, atomer_orders as native
import test_atomer_order_export_source as fixtures


class DeliveryNativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.NativeExportTest.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        fixtures.NativeExportTest.tearDownClass.__func__(cls)

    def test_order_note_appends_once_and_preserves_prior_note(self):
        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        page_title = f"<title>{native.PROJECT_TITLE}</title>"
        note = ["Interná poznámka skladu"]
        posts = []
        marker = "Hub · TEST-2026-000001 · https://hub.biketrek.sk/invoices/12"

        def answer(route):
            req = route.request
            if req.url == native.LOGIN:
                body = (
                    (
                        '<form method="post"><input name="email" type="text"><input type="password" name="password">'
                        '<input type="submit" name="btnAdminLogin"></form>'
                    )
                    if req.method == "GET"
                    else page_title
                )
            else:
                if req.method == "POST":
                    data = parse_qs(req.post_data)
                    self.assertEqual(data["chbOznacObjednavka42"], ["on"])
                    self.assertNotIn("chbPrepis", data)
                    posts.append(data["tbNotation"][0])
                    note.append(posts[-1])
                body = page_title + (
                    '<div class="detailObjednavky"><div class="hlavicka"><span class="cislo">Objednávka 42</span></div></div>'
                    '<div rel="ajaxeditaction=btnUpravDetailNoteAdmin&amp;modul=eshop-objednavky&amp;id_item=42">'
                    + "<br>".join(note)
                    + '</div><form method="post" id="formularAkcii"><input type="checkbox" name="chbOznacObjednavka42">'
                    '<select id="cbAkcii"><option>-</option><option>doplniť text do internej poznámky...</option></select>'
                    '<textarea name="tbNotation"></textarea><input type="checkbox" id="chbPrepis" name="chbPrepis">'
                    '<input type="submit" value="Potvrdiť"></form>'
                )
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        context.route("**/*", answer)
        job = dict(kind="note", order="42", note=marker)
        creds = dict(username="fixture", password="fixture")
        with self.assertRaisesRegex(writer.DeliveryError, "not_observed"):
            writer.apply(context, creds, job, True)
        self.assertFalse(posts)
        writer.apply(context, creds, job, False)
        writer.apply(context, creds, job, False)
        self.assertEqual(posts, [marker])
        self.assertEqual(note[0], "Interná poznámka skladu")

    def test_catalog_updates_one_variant_and_checks_remote_value(self):
        ctx = self.browser.new_context(service_workers="block")
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        state = {"availability": "do 5 dní", "visible": False, "sibling": "do 5 dní", "writes": 0}

        def answer(route):
            req = route.request
            if req.method == "POST":
                data = parse_qs(req.post_data)
                self.assertEqual(data["id"], ["43"])
                state["writes"] += 1
                if "availability" in data:
                    state["availability"] = data["availability"][0]
                else:
                    state["visible"] = not state["visible"]
                route.fulfill(body="ok")
                return

            def rel(action):
                return f"ajaxeditaction={action}&amp;modul=eshop-tovar-kategorie&amp;id_item=43"

            title = "viditeľný" if state["visible"] else "neviditeľný"
            body = f'''<title>{native.PROJECT_TITLE}</title><table><tr id="tr_parent_41"><td><div class="ed-editable" rel="ajaxeditaction=btnUpravKatalogoveCislo&amp;id_item=41">PARENT</div></td></tr>
            <tr class="tab_parent_41 varianty_zoznam"><td><div class="ed-editable" rel="{rel("btnUpravKatalogoveCislo")}">NF-M</div></td>
            <td rel="{rel("btnUpravEAN")}">1234567890123</td><td rel="{rel("btnUpravDodaciuDobu")}" onclick="editor.hidden=false">{state["availability"]}</td>
            <td><button rel="{rel("btnUpravViditelnost")}" class="tovar-visible" title="{title}" onclick="visibility(this)">V</button></td></tr></table>
            <form id="editor" hidden onsubmit="save(event)"><input name="ajax_id_item" value="43"><input name="ajax_edit_action" value="btnUpravDodaciuDobu">
              <input name="ajax_nastavenia_variant" type="checkbox"><select name="ajax_value"><option>do 5 dní</option><option>SKLADOM</option></select>
              <input type="submit" name="btnSaveEditable"></form>
            <script>async function save(e){{e.preventDefault();await fetch('/admin/inline',{{method:'POST',body:new URLSearchParams({{id:43,availability:editor.ajax_value.value}})}});editor.hidden=true;}}
            async function visibility(b){{await fetch('/admin/inline',{{method:'POST',body:'id=43'}});b.title='viditeľný';}}</script>'''
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

        ctx.route("**/*", answer)
        job = dict(
            kind="catalog",
            code="NF-M",
            parent="PARENT",
            ean="1234567890123",
            before={"availability": "do 5 dní", "visibility": False},
            after={"availability": "SKLADOM", "visibility": True},
        )
        writer.catalog(page, job, False)
        writer.catalog(page, job, True)
        writer.catalog(page, job, False)
        self.assertEqual(
            state, {"availability": "SKLADOM", "visible": True, "writes": 2, "sibling": "do 5 dní"}
        )
        state["availability"] = "overíme"
        with self.assertRaisesRegex(writer.DeliveryError, "remote_changed"):
            writer.catalog(page, job, False)
        with self.assertRaisesRegex(writer.DeliveryError, "identity_changed"):
            writer.catalog(page, {**job, "ean": "999"}, False)
        self.assertEqual(state["writes"], 2)
